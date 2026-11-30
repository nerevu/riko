# vim: sw=4:ts=4:expandtab
"""
Checks the declared dependency bounds against PyPI and the resolver.

``manage lint --deps`` holds imports to the declared dependencies; this module holds
the declared bounds to the releases they admit, and reports three kinds of bound:

- ``cap``: an upper bound that excludes the newest release older than the
  ``[tool.uv] exclude-newer`` window;
- ``unreachable-floor``: a ``>=`` floor the resolver never picks, because another
  requirement lifts it (``uv pip compile --resolution lowest-direct``);
- ``broken-floor``: the floors do not resolve, or riko fails to install or import at
  them on the oldest supported Python.

Runtime dependencies and extras resolve without the dependency groups, so a dev tool
that lifts a shared dependency never flags a runtime floor; each group's own
requirements resolve with every group. When PyPI is unreachable the check warns and
reports nothing.
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import UTC, datetime, timedelta
from itertools import chain
from subprocess import CalledProcessError, run
from typing import TYPE_CHECKING, Literal, NamedTuple, NotRequired, TypedDict
from urllib.request import Request, urlopen

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from riko.base._guards import require_listlike, require_mapping
from riko.base._iterutils import gen_instances
from riko.base._require_guards import require_instances, require_str

from ._gen_blocks import load_pyproject

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence
    from pathlib import Path

type BoundKind = Literal["cap", "unreachable-floor", "broken-floor"]

_WINDOW = re.compile(r"(\d+)\s*(day|week)s?")
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)", re.MULTILINE)
_PYPI_RELEASES = "https://pypi.org/pypi/{name}/json"
_PYPI_INDEX = "https://pypi.org/simple/"
_PROBE_TIMEOUT = 10
_RELEASES_TIMEOUT = 30
_UPPER_OPERATORS = frozenset({"<", "<="})
_uv: str | None = shutil.which("uv")
UNREACHABLE_WARNING = (
    "Warning: PyPI is unreachable; skipping the dependency bounds check."
)


class _ReleaseFile(TypedDict):
    """The fields of a PyPI release file that decide whether its release counts."""

    upload_time_iso_8601: str
    yanked: NotRequired[bool]


class BoundIssue(NamedTuple):
    """
    A declared dependency bound that PyPI or the resolver contradicts.

    Attributes:

        kind: Which bound is wrong: a ``cap``, an ``unreachable-floor``, or a
            ``broken-floor``.

        name: The normalized distribution name (``riko`` for the floor set as a whole).
        constraint: The declared version specifier, or ``""`` for the floor set.
        evidence: What contradicts the bound, e.g. ``excludes 4.0.0``.

    """

    kind: BoundKind
    name: str
    constraint: str
    evidence: str

    def __str__(self) -> str:
        """Renders the issue as one aligned ``kind name constraint evidence`` line."""
        return f"{self.kind:18} {self.name:22} {self.constraint:22} {self.evidence}"


class DeclaredBounds(NamedTuple):
    """
    The requirements and resolution settings ``pyproject.toml`` declares.

    Attributes:

        runtime: The ``[project]`` dependencies and every extra's requirements.
        groups: The string requirements of every dependency group.
        group_names: The dependency group names.
        extras: The optional extra names.
        python: The oldest supported Python, e.g. ``3.12``.
        window: How old a release must be before ``uv`` resolves it.

    """

    runtime: tuple[Requirement, ...]
    groups: tuple[Requirement, ...]
    group_names: tuple[str, ...]
    extras: tuple[str, ...]
    python: str
    window: timedelta

    @classmethod
    def from_pyproject(cls, pyproject: Path) -> DeclaredBounds:
        """
        Builds the declared bounds from a ``pyproject.toml``.

        Args:

            pyproject: The ``pyproject.toml`` declaring the dependencies.

        Returns:

            The declared bounds; an identical repeated requirement appears once.

        Raises:

            ValueError:

                - If ``[tool.uv] exclude-newer`` is not a day or week count.
                - If a table or list ``pyproject`` declares has the wrong shape.

        Examples:

            >>> from riko.base._paths import PYPROJECT
            >>> bounds = DeclaredBounds.from_pyproject(PYPROJECT)
            >>> bounds.python, bounds.window.days, "dev" in bounds.group_names
            ('3.12', 7, True)

        """
        document = load_pyproject(pyproject)
        project = require_mapping(document["project"], "project", error=ValueError)
        table = project.get("optional-dependencies", {})
        extras = require_mapping(table, "optional-dependencies", error=ValueError)
        declared = document.get("dependency-groups", {})
        groups = require_mapping(declared, "dependency-groups", error=ValueError)
        lists = (
            require_listlike(g, "a group", error=ValueError) for g in groups.values()
        )
        listed = chain.from_iterable(lists)
        requires = project.get("requires-python", ">=3")
        python = require_str(requires, "requires-python", error=ValueError)
        tool = require_mapping(document.get("tool", {}), "tool", error=ValueError)
        uv = require_mapping(tool.get("uv", {}), "uv", error=ValueError)
        window = uv.get("exclude-newer", "")
        match = _WINDOW.search(str(window))

        if window != "" and match is None:
            raise ValueError(f"cannot read [tool.uv] exclude-newer {window!r}")

        days = 0 if match is None else int(match[1]) * (7 if match[2] == "week" else 1)
        deps = project.get("dependencies", [])
        required = require_listlike(deps, "dependencies", error=ValueError)
        optional = (
            require_listlike(e, "an extra", error=ValueError) for e in extras.values()
        )
        runtime = require_instances(
            str, chain(required, *optional), "dependencies", error=ValueError
        )

        return cls(
            runtime=_dedupe(runtime),
            groups=_dedupe(gen_instances(listed, str)),
            group_names=tuple(groups),
            extras=tuple(extras),
            python=python.removeprefix(">=").strip(),
            window=timedelta(days=days),
        )


def _dedupe(entries: Iterable[str]) -> tuple[Requirement, ...]:
    """Parses requirement strings in order, dropping identical repeats."""
    return tuple(dict.fromkeys(map(Requirement, entries)))


def _parse_version(text: str) -> Version | None:
    """Parses a release version, or gives ``None`` for a non-PEP 440 legacy one."""
    try:
        version = Version(text)
    except InvalidVersion:
        version = None

    return version


def is_floor_reached(floor: str, picked: str) -> bool:
    """
    Checks whether a resolver pick honors a ``>=`` floor rather than lifting it.

    A pick whose release starts with the floor's release reaches it, so a stub
    package's date-suffixed release (``3.4.2.20241115``) reaches a ``3.4.2`` floor.

    Args:

        floor: The declared floor version.
        picked: The version the lowest-direct resolution picks.

    Returns:

        Whether the floor is reachable.

    Examples:

        >>> is_floor_reached("3.4.2", "3.4.2.20241115")
        True
        >>> is_floor_reached("0.12.0", "0.13.2")
        False

    """
    low, high = Version(floor), Version(picked)
    return high <= low or high.release[: len(low.release)] == low.release


def has_pypi_access() -> bool:
    """Checks whether the PyPI index answers within the probe timeout."""
    request = Request(_PYPI_INDEX, method="HEAD")

    try:
        with urlopen(request, timeout=_PROBE_TIMEOUT):  # noqa: S310 (fixed https URL)
            reachable = True
    except OSError:
        reachable = False

    return reachable


def load_newest_release(name: str, cutoff: datetime) -> Version | None:
    """
    Loads a distribution's newest final release with an unyanked file by ``cutoff``.

    Args:

        name: The distribution name.
        cutoff: The latest upload time a release may have.

    Returns:

        The newest eligible release, or ``None`` when PyPI lists none.

    """
    url = _PYPI_RELEASES.format(name=name)

    with urlopen(url, timeout=_RELEASES_TIMEOUT) as response:  # noqa: S310 (fixed https URL)
        releases: dict[str, list[_ReleaseFile]] = json.load(response)["releases"]

    def is_eligible(file: _ReleaseFile) -> bool:
        valid = datetime.fromisoformat(file["upload_time_iso_8601"]) <= cutoff
        return valid and not file.get("yanked")

    eligible = [
        version
        for text, files in releases.items()
        if any(filter(is_eligible, files))
        and (version := _parse_version(text)) is not None
        and not version.is_prerelease
    ]
    return max(eligible, default=None)


def gen_cap_issues(
    requirements: Sequence[Requirement], cutoff: datetime
) -> Iterator[BoundIssue]:
    """
    Generates an issue per upper bound that excludes the newest eligible release.

    Args:

        requirements: The declared requirements.
        cutoff: The latest upload time a release may have.

    Yields:

        One ``cap`` issue per capped requirement whose newest release it excludes.

    """
    for requirement in requirements:
        operators = {spec.operator for spec in requirement.specifier}
        newest = None

        if operators & _UPPER_OPERATORS:
            newest = load_newest_release(requirement.name, cutoff)

        if newest is not None and newest not in requirement.specifier:
            constraint = str(requirement.specifier)
            name = canonicalize_name(requirement.name)
            yield BoundIssue("cap", name, constraint, f"excludes {newest}")


def load_lowest_pins(pyproject: Path, python: str, *groups: str) -> dict[str, str]:
    """
    Loads the versions ``uv``'s lowest-direct resolution picks for every extra.

    Args:

        pyproject: The ``pyproject.toml`` to resolve.
        python: The Python version to resolve for.
        groups: The dependency groups to resolve along with the project.

    Returns:

        Each picked distribution's normalized name mapped to its version.

    Raises:

        RuntimeError: If ``uv`` is not installed.
        CalledProcessError: If the floors do not resolve.

    """
    if not _uv:
        raise RuntimeError("uv not found")

    args = [_uv, "pip", "compile", str(pyproject), "--all-extras", "--quiet"]
    args += ["--no-header", "--resolution", "lowest-direct", "-p", python]
    args += chain.from_iterable(("--group", f"{pyproject}:{g}") for g in groups)
    done = run(args, capture_output=True, text=True, check=True)
    pins = _PIN.findall(done.stdout)
    return {canonicalize_name(name): version for name, version in pins}


def gen_floor_issues(
    requirements: Sequence[Requirement], pins: Mapping[str, str]
) -> Iterator[BoundIssue]:
    """
    Generates an issue per ``>=`` floor the resolver lifts.

    Args:

        requirements: The declared requirements.
        pins: The lowest-direct resolution's picks, keyed by normalized name.

    Yields:

        One ``unreachable-floor`` issue per floor the resolver picks above.

    """
    for requirement in requirements:
        name = canonicalize_name(requirement.name)
        floors = [s.version for s in requirement.specifier if s.operator == ">="]
        picked = pins.get(name)

        if floors and picked is not None and not is_floor_reached(floors[0], picked):
            constraint = str(requirement.specifier)
            evidence = f"resolver picks {picked}"
            yield BoundIssue("unreachable-floor", name, constraint, evidence)


def _get_error_summary(text: str) -> str:
    """Gets a tool's error headline: its first ``×`` line, else its last line."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    headlines = [line.removeprefix("× ") for line in lines if line.startswith("×")]
    return next(iter(headlines), lines[-1] if lines else "no error output")


def gen_install_issues(root: Path, bounds: DeclaredBounds) -> Iterator[BoundIssue]:
    """
    Generates an issue when riko fails to install or import at its floors.

    Runs ``import riko`` in an isolated environment on the oldest supported Python,
    with riko and every extra installed at the lowest direct versions.

    Args:

        root: The repository root holding ``pyproject.toml``.
        bounds: The declared bounds.

    Yields:

        At most one ``broken-floor`` issue, carrying the failure's headline.

    Raises:

        RuntimeError: If ``uv`` is not installed.

    """
    if not _uv:
        raise RuntimeError("uv not found")

    target = f"riko[{','.join(bounds.extras)}] @ {root.as_uri()}"
    isolated = ["--isolated", "--no-project", "-q", "-p", bounds.python]
    floors = ["--resolution", "lowest-direct", "--with", target]
    command = [_uv, "run", *isolated, *floors, "python", "-I", "-c", "import riko"]
    done = run(command, check=False, capture_output=True, text=True)

    if done.returncode:
        yield BoundIssue("broken-floor", "riko", "", _get_error_summary(done.stderr))


def load_bound_issues(
    pyproject: Path, *, now: datetime | None = None
) -> list[BoundIssue]:
    """
    Loads every bound issue, or warns and loads none when PyPI does not answer.

    Args:

        pyproject: The ``pyproject.toml`` whose bounds are checked.

    Kwargs:

        now: The current time the ``exclude-newer`` window counts back from (default:
            now).

    Returns:

        The ``cap`` issues, then the ``unreachable-floor`` or floor-resolution
        ``broken-floor`` issues, then any install ``broken-floor`` issue.

    Raises:

        RuntimeError: If ``uv`` is not installed.

    """
    bounds = DeclaredBounds.from_pyproject(pyproject)
    cutoff = (datetime.now(UTC) if now is None else now) - bounds.window
    requirements = (*bounds.runtime, *bounds.groups)

    try:
        caps = list(gen_cap_issues(requirements, cutoff)) if has_pypi_access() else None
    except OSError:
        caps = None

    if caps is None:
        print(UNREACHABLE_WARNING)
        issues: list[BoundIssue] = []
    else:
        issues = caps

        try:
            runtime = load_lowest_pins(pyproject, bounds.python)
            grouped = load_lowest_pins(pyproject, bounds.python, *bounds.group_names)
        except CalledProcessError as error:
            evidence = f"floors do not resolve: {_get_error_summary(error.stderr)}"
            issues.append(BoundIssue("broken-floor", "riko", "", evidence))
        else:
            issues += gen_floor_issues(bounds.runtime, runtime)
            issues += gen_floor_issues(bounds.groups, grouped)

        issues += gen_install_issues(pyproject.parent, bounds)

    return issues
