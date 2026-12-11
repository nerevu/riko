# vim: sw=4:ts=4:expandtab
"""
Checks the external tripwires planned work waits for against GitHub.

``manage lint --external`` asks GitHub, through the ``gh`` CLI, whether each external
condition a slice waits for has happened, and how far each watched downstream project
lags behind the upstream project it bundles. Every tripwire reports one state:

- ``waiting``: nothing has happened yet: the issue is open, the repository does not
  exist, or the lag is under the watch's threshold;
- ``tripped``: the issue closed as completed, the repository exists, or the lag
  reached the threshold, so the work it blocks can move;
- ``dropped``: the issue closed for another reason, so the wait will never end;
- ``unknown``: GitHub's answer does not settle it, e.g. the issue or the downstream
  release is missing, or the bundled version is unreadable.

The lag counts from the oldest upstream release newer than the bundled version; while
the bundled version is the newest final release, there is no lag. Complete and
deferred slices are not checked. When GitHub is unreachable or ``gh`` is not signed
in, the check warns and reports nothing.
"""

from __future__ import annotations

import json
import shutil
from base64 import b64decode
from datetime import UTC, datetime, timedelta
from itertools import takewhile
from subprocess import CalledProcessError, TimeoutExpired, run
from typing import TYPE_CHECKING, Literal, NamedTuple

from riko.base._guards import is_mapping, require_listlike, require_mapping
from riko.base._iterutils import gen_instances
from riko.base._require_guards import require_str

from ._planning import Lane

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from ._planning import PlanningData, Wait, Watch

type TripState = Literal["waiting", "tripped", "dropped", "unknown"]

_PROBE_TIMEOUT = 10
_API_TIMEOUT = 30
_SETTLED = frozenset({"complete", "deferred"})
_gh: str | None = shutil.which("gh")
OFFLINE_WARNING = (
    "Warning: GitHub is unreachable or gh is not signed in; skipping the external "
    "tripwire check."
)


class TripwireReport(NamedTuple):
    """
    The state of one external tripwire.

    Attributes:
        state: Whether the tripwire is ``waiting``, ``tripped``, ``dropped``, or
            ``unknown``.

        tripwire: The issue or repository waited for, or the watched release lag.
        blocks: The slice ref a wait blocks, or the lane id a watch belongs to.
        evidence: What GitHub reports, e.g. ``closed as completed``.

    """

    state: TripState
    tripwire: str
    blocks: str
    evidence: str

    def __str__(self) -> str:
        """Renders the report as one aligned ``state tripwire blocks evidence`` line."""
        return f"{self.state:8} {self.tripwire:44} {self.blocks:28} {self.evidence}"

    @classmethod
    def from_wait(
        cls, wait: Wait, blocks: str, payload: Mapping[str, object] | None
    ) -> TripwireReport:
        """
        Builds a wait's report from GitHub's issue or repository payload.

        Args:
            wait: The issue or repository waited for.
            blocks: The ref of the slice that waits.
            payload: The issue or repository GitHub returns, or ``None`` when GitHub
                has no such issue or repository.

        Returns:
            The report.

        Examples:
            >>> from riko.cli._planning import Wait
            >>> payload = {"state": "closed", "state_reason": "completed"}
            >>> wait = Wait("astral-sh/ty", 622)
            >>> report = TripwireReport.from_wait(wait, "type-checker.ty", payload)
            >>> report.state, report.evidence
            ('tripped', 'closed as completed')

        """
        state: TripState
        reason = None if payload is None else payload.get("state_reason")

        if wait.number is None:
            state = "waiting" if payload is None else "tripped"
            evidence = "no such repository" if payload is None else "exists"
        elif payload is None:
            state, evidence = "unknown", "no such issue"
        elif payload.get("state") == "open":
            state, evidence = "waiting", "open"
        elif reason == "completed":
            state, evidence = "tripped", "closed as completed"
        else:
            state, evidence = "dropped", f"closed as {reason}"

        return cls(state, str(wait), blocks, evidence)

    @classmethod
    def from_watch(
        cls,
        lane: str,
        watch: Watch,
        tag: str | None,
        bundled: str | None,
        releases: Sequence[Mapping[str, object]],
        now: datetime,
    ) -> TripwireReport:
        """
        Builds a watch's report from the downstream release and the upstream ones.

        Args:
            lane: The id of the lane that watches.
            watch: The watched release lag.
            tag: The downstream project's latest release tag, or ``None`` when it
                has no release.

            bundled: The upstream version that release bundles, or ``None`` when its
                version file has none.

            releases: The upstream releases, newest first; drafts and prereleases
                are skipped.

            now: The current time the lag counts up to.

        Returns:
            The report.

        """
        state: TripState
        tripwire = f"{watch.tracks} in {watch.repo}"
        final = [r for r in releases if not r.get("draft") and not r.get("prerelease")]
        tags = [require_str(r.get("tag_name"), "tag_name") for r in final]
        version = None if bundled is None else bundled.removeprefix("v")
        newer = list(takewhile(lambda name: name.removeprefix("v") != version, tags))

        if tag is None:
            state, evidence = "unknown", f"no release of {watch.repo}"
        elif bundled is None:
            state, evidence = "unknown", f"no version in {watch.version_file} at {tag}"
        elif len(newer) == len(tags):
            evidence = f"{bundled} is not among the newest {watch.tracks} releases"
            state = "unknown"
        elif newer:
            published = require_str(final[len(newer) - 1].get("published_at"), "date")
            lag = now - datetime.fromisoformat(published)
            state = "tripped" if lag >= timedelta(days=watch.days) else "waiting"
            evidence = f"{newer[-1]} out {lag.days} days; {tag} bundles {bundled}"
        else:
            state, evidence = "waiting", f"{tag} bundles {bundled}, the newest"

        return cls(state, tripwire, lane, evidence)


def has_gh_access() -> bool:
    """
    Checks whether GitHub answers ``gh`` within the probe timeout.

    Returns:
        ``True`` when ``gh`` is signed in and GitHub answers.

    Raises:
        RuntimeError: If ``gh`` is not installed.

    """
    if _gh is None:
        raise RuntimeError("gh not found")

    command = [_gh, "api", "rate_limit"]

    try:
        done = run(command, check=False, capture_output=True, timeout=_PROBE_TIMEOUT)
    except (TimeoutExpired, OSError):
        reachable = False
    else:
        reachable = not done.returncode

    return reachable


def load_api(path: str) -> object | None:
    """
    Loads a GitHub REST API path through ``gh``.

    Args:
        path: The API path, e.g. ``repos/astral-sh/ty/issues/622``.

    Returns:
        The parsed JSON response, or ``None`` when GitHub answers 404.

    Raises:
        RuntimeError: If ``gh`` is not installed.
        CalledProcessError: If ``gh`` fails for any other reason.

    """
    if _gh is None:
        raise RuntimeError("gh not found")

    command = [_gh, "api", path]
    done = run(
        command, check=False, capture_output=True, text=True, timeout=_API_TIMEOUT
    )

    if done.returncode and "HTTP 404" not in done.stderr:
        raise CalledProcessError(done.returncode, command, done.stdout, done.stderr)

    response: object = None if done.returncode else json.loads(done.stdout)
    return response


def load_bundled_version(watch: Watch, tag: str) -> str | None:
    """
    Loads the upstream version a downstream release bundles.

    Args:
        watch: The watched release lag naming the downstream version file.
        tag: The downstream release tag to read the file at.

    Returns:
        The file's JSON ``version``, or ``None`` when the file is missing, is not
        JSON, or has no string ``version``.

    """
    payload = load_api(f"repos/{watch.repo}/contents/{watch.version_file}?ref={tag}")
    contents = {} if payload is None else require_mapping(payload, "contents")
    encoded = contents.get("content")
    text = encoded if isinstance(encoded, str) else ""

    try:
        document: object = json.loads(b64decode(text))
    except ValueError:
        document = None

    version = document.get("version") if is_mapping(document) else None
    return version if isinstance(version, str) else None


def load_tripwire_reports(
    data: PlanningData, *, now: datetime | None = None
) -> list[TripwireReport]:
    """
    Loads every tripwire report, or warns and loads none when GitHub does not answer.

    Args:
        data: The planning data whose waits and watches are checked.

    Keyword Args:
        now: The current time release lags count up to (default: now).

    Returns:
        One report per wait of each slice that is not complete or deferred, then one
        per lane watch.

    Raises:
        RuntimeError: If ``gh`` is not installed.

    """
    current = datetime.now(UTC) if now is None else now
    slices = data.slices.items()
    open_slices = [(r, s) for r, s in slices if data.get_status(r) not in _SETTLED]
    waits = [(wait, ref) for ref, item in open_slices for wait in item.waits_for]
    lanes = gen_instances(data.containers.values(), Lane)
    watches = [(lane.id, lane.watch) for lane in lanes if lane.watch is not None]
    reports: list[TripwireReport] | None = None

    try:
        if has_gh_access():
            payloads: dict[Wait, Mapping[str, object] | None] = {}

            for wait in dict.fromkeys(wait for wait, _ in waits):
                suffix = "" if wait.number is None else f"/issues/{wait.number}"
                payload = load_api(f"repos/{wait.repo}{suffix}")
                found = None if payload is None else require_mapping(payload, "body")
                payloads[wait] = found

            reports = [TripwireReport.from_wait(w, r, payloads[w]) for w, r in waits]

            for lane, watch in watches:
                latest = load_api(f"repos/{watch.repo}/releases/latest")
                release = {} if latest is None else require_mapping(latest, "release")
                name = release.get("tag_name")
                tag = None if name is None else require_str(name, "tag_name")
                bundled = None if tag is None else load_bundled_version(watch, tag)
                page = load_api(f"repos/{watch.tracks}/releases?per_page=100")
                listed = () if page is None else require_listlike(page, "releases")
                releases = [require_mapping(entry, "release") for entry in listed]
                report = TripwireReport.from_watch(
                    lane, watch, tag, bundled, releases, current
                )
                reports.append(report)
    except (CalledProcessError, TimeoutExpired, OSError):
        reports = None

    if reports is None:
        print(OFFLINE_WARNING)

    return [] if reports is None else reports
