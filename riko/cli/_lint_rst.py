# vim: sw=4:ts=4:expandtab

"""reStructuredText rendering and internal-link lint for the manage CLI."""

from __future__ import annotations

import re
from glob import glob
from io import StringIO
from itertools import chain, count
from os.path import basename, dirname, exists, isdir, join
from pathlib import Path
from subprocess import check_output
from typing import TYPE_CHECKING

from riko.base._paths import ARCHIVE_DIR, ROOT_DIR
from riko.base._strutils import get_indent

from ._docstyle import (
    EXTRA_READ_MESSAGE,
    RUN_BINDING_MESSAGE,
    gen_extra_reads,
    gen_run_bindings,
)

try:
    from docutils import nodes
    from docutils.core import publish_doctree
except ImportError:
    publish_doctree = None
    nodes = None


if TYPE_CHECKING:
    from collections.abc import Iterator

    from docutils.nodes import Node, document

_TARGET_RE = re.compile(r"^\.\. _(?P<name>.+?): (?P<uri>\S.*)$", re.MULTILINE)
_LINE_ANCHOR_RE = re.compile(r"^L\d")
_PYTHON_BLOCK_RE = re.compile(r"^(?P<indent>\s*)\.\. code-block:: python\s*$")
_NOTE_RE = re.compile(r"^\s*\.\. note::\s*$")
_PENDING_NOTE = "Pending."
_PROMPT = ">>>"
PLAIN_BLOCK_MESSAGE = (
    "Python code block without '>>>' prompts needs a leading '#' comment or an "
    f"adjacent '{_PENDING_NOTE}' note"
)
UNRENDERED_LITERAL_MESSAGE = (
    "inline literal nested in **bold**/*emphasis* renders as raw backticks"
)


def _get_block_end(lines: list[str], start: int, indent: int) -> int:
    """Gets the index just past the directive body that starts at ``start``."""
    end = start

    while end < len(lines) and (
        not lines[end].strip() or get_indent(lines[end]) > indent
    ):
        end += 1

    return end


def _is_pending_note(lines: list[str], index: int) -> bool:
    """Checks whether the directive at ``index`` is a note that begins ``Pending.``."""
    content = next((line for line in lines[index + 1 :] if line.strip()), "")
    note_match = _NOTE_RE.match(lines[index])
    return bool(note_match) and content.strip().startswith(_PENDING_NOTE)


def gen_plain_block_lines(text: str) -> Iterator[int]:
    """
    Finds the Python code blocks in ``text`` that neither run nor say why not.

    A ``.. code-block:: python`` without ``>>>`` prompts is never executed as a doctest,
    so it must mark itself as intentional: its first line is a ``#`` comment (naming the
    file it depicts or why it does not run), or a ``.. note::`` whose text begins
    ``Pending.`` sits immediately before or after it.

    Args:
        text: The RST source.

    Yields:
        int: The 1-based line number of each unmarked directive.

    Examples:
        >>> doctest = ".. code-block:: python\\n\\n    >>> 1 + 1\\n    2\\n"
        >>> list(gen_plain_block_lines(doctest))
        []
        >>> plain = ".. code-block:: python\\n\\n    x = 1\\n"
        >>> list(gen_plain_block_lines(plain))
        [1]

    """
    lines = text.splitlines()

    for index, line in enumerate(lines):
        if match := _PYTHON_BLOCK_RE.match(line):
            indent = len(match["indent"])
            end = _get_block_end(lines, index + 1, indent)
            block = lines[index + 1 : end]
            body = [stripped for raw in block if (stripped := raw.strip())]
            runs = any(stripped.startswith(_PROMPT) for stripped in body)
            commented = bool(body) and body[0].startswith("#")
            before = index - 1

            while before >= 0 and (
                not lines[before].strip() or get_indent(lines[before]) > indent
            ):
                before -= 1

            pos = (i for i in range(end, len(lines)) if lines[i].strip())
            after = next(pos, len(lines))
            preceded = before >= 0 and _is_pending_note(lines, before)
            followed = after < len(lines) and _is_pending_note(lines, after)
            noted = preceded or followed

            if not (runs or commented or noted):
                yield index + 1


def _gen_ancestors(node: Node) -> Iterator[Node]:
    """Walks up from a node's parent to the document root."""
    current = node.parent

    while current is not None:
        yield current
        current = current.parent


def _get_node_line(node: Node) -> int:
    """Gets the source line of the nearest ancestor that records one."""
    current: Node | None = node
    line = None

    while current is not None and line is None:
        line, current = current.line, current.parent

    return 0 if line is None else line


def gen_unrendered_literal_lines(doctree: document) -> Iterator[tuple[int, str]]:
    """
    Finds the inline literals in ``doctree`` that render as raw backticks.

    RST does not nest inline markup, so a double-backtick literal inside ``**bold**``
    or ``*emphasis*`` shows its backticks verbatim. Backticks inside code blocks,
    comments, and raw directives are their own content and pass.

    Args:
        doctree: The parsed RST document.

    Yields:
        tuple[int, str]: The source line and text of each offending node.

    Examples:
        >>> from docutils.core import publish_doctree
        >>> quiet = {"report_level": 5}
        >>> nested = publish_doctree("**Drop ``x`` now**", settings_overrides=quiet)
        >>> list(gen_unrendered_literal_lines(nested))
        [(1, 'Drop ``x`` now')]
        >>> split = publish_doctree("**Drop** ``x`` **now**", settings_overrides=quiet)
        >>> list(gen_unrendered_literal_lines(split))
        []

    """
    if nodes is None:
        raise RuntimeError("docutils not found")
    else:
        for text in doctree.findall(nodes.Text):
            in_literal = isinstance(text.parent, nodes.literal)
            ancestors = _gen_ancestors(text)
            fixed = any(isinstance(node, nodes.FixedTextElement) for node in ancestors)

            if "``" in text and not (in_literal or fixed):
                yield _get_node_line(text), str(text)


def gen_skipped_example_issues(text: str, name: str) -> Iterator[str]:
    """
    Finds doctest examples that break once those needing async support are skipped.

    An RST file runs as one doctest named after the file, so a ``run(`` result it binds
    or a name it imports from the async extra is undefined for the examples after it.

    Args:
        text: The RST source.
        name: The file name, which decides whether the whole doctest is skipped.

    Yields:
        One problem message per binding line or name read too early.

    Examples:
        >>> text = ">>> import anyio\\n>>> anyio.sleep\\n"
        >>> list(gen_skipped_example_issues(text, "FAQ.rst"))  # doctest: +ELLIPSIS
        ['reads anyio from an import that is skipped without async support ...']
        >>> list(gen_skipped_example_issues(text, "ASYNC.rst"))
        []

    """
    lines = gen_run_bindings(text, name)
    reads = gen_extra_reads(text, name)
    yield from (f"{RUN_BINDING_MESSAGE}: {line}" for line in lines)
    yield from map(EXTRA_READ_MESSAGE.format, reads)


def gen_anchors(*titles: str) -> Iterator[str]:
    """Generates the unique GitHub anchor of each heading, in document order."""
    used: set[str] = set()

    for title in titles:
        kept = "".join(c for c in title.strip().lower() if c.isalnum() or c in " -_")
        base = kept.replace(" ", "-")
        suffixed = (f"{base}-{index}" for index in count(1))
        anchor = next(name for name in chain([base], suffixed) if name not in used)
        used.add(anchor)
        yield anchor


def _gen_doc_files(*where: str) -> Iterator[str]:
    """
    Resolves the RST files to check.

    Without ``where``, uses the tracked RST files outside the archived internal docs.
    """
    if where:
        for location in where:
            if isdir(location):
                yield from glob(str(Path(location) / "*.rst"))
            elif Path(location).suffix == ".rst":
                yield str(location)
    else:
        args = ["git", "ls-files", "*.rst"]

        for name in check_output(args, cwd=ROOT_DIR, text=True).splitlines():
            if not (path := ROOT_DIR / name).is_relative_to(ARCHIVE_DIR):
                yield str(path)


def _render_rst(path: str) -> tuple[str, document]:
    """Reads and parses an RST file into source text and doctree."""
    if not publish_doctree:
        raise RuntimeError("docutils not found")

    with open(path, encoding="utf-8") as f:
        text = f.read()

    overrides = {
        "report_level": 2,
        "halt_level": 5,
        "warning_stream": StringIO(),
        "input_encoding": "utf-8",
    }
    return text, publish_doctree(text, source_path=path, settings_overrides=overrides)


def _get_doc_anchors(doctree: document) -> set[str]:
    """Computes the GitHub heading anchors a rendered document exposes."""
    if nodes is None:
        raise RuntimeError("docutils not found")

    sections = (nodes.section, nodes.document)
    titles = doctree.findall(nodes.title)
    found = (node.astext() for node in titles if isinstance(node.parent, sections))
    return set(gen_anchors(*found))


def _render_errors(path: str, doctree: document) -> list[str]:
    """Collects docutils warning, error, and severe messages."""
    if nodes is None:
        raise RuntimeError("docutils not found")
    else:
        return [
            f"{path}:{node.get('line', '?')}: [{node['type']}] "
            f"{node.children[0].astext()}"
            for node in doctree.findall(nodes.system_message)
            if node["level"] >= 2
        ]


def _get_link_errors(path: str, text: str, cache: dict[str, set[str]]) -> list[str]:
    """
    Collects internal RST hyperlinks whose target file or anchor is missing.

    Renders a target document and caches its anchors on first use.
    """
    base_dir = dirname(path)
    errors: list[str] = []

    for match in _TARGET_RE.finditer(text):
        uri = match["uri"].strip()
        ref_path, _, anchor = uri.partition("#")
        target = join(base_dir, ref_path) if ref_path else path
        external = uri.startswith(("http://", "https://", "mailto:", "//"))

        if external:
            continue
        elif ref_path and not exists(target):
            errors.append(f"{path}: broken target '{uri}' (missing file)")
        elif anchor and not _LINE_ANCHOR_RE.match(anchor) and target.endswith(".rst"):
            where = ref_path or basename(path)

            if target not in cache:
                try:
                    cache[target] = _get_doc_anchors(_render_rst(target)[1])
                except OSError:
                    cache[target] = set()

            if anchor not in cache[target]:
                errors.append(f"{path}: unknown anchor '#{anchor}' in {where}")

    return errors


def lint_rst(*where: str) -> int:
    """Validates RST rendering, links, code blocks, literals, and skipped examples."""
    if publish_doctree is None:
        raise RuntimeError("docutils not found")

    cache: dict[str, set[str]] = {}
    problems: list[str] = []

    for path in _gen_doc_files(*where):
        text, doctree = _render_rst(path)
        cache[path] = _get_doc_anchors(doctree)
        lines = gen_unrendered_literal_lines(doctree)
        skipped = gen_skipped_example_issues(text, basename(path))
        problems.extend(_render_errors(path, doctree))
        problems.extend(f"{path}: {problem}" for problem in skipped)
        problems.extend(_get_link_errors(path, text, cache))
        problems.extend(
            f"{path}:{lineno}: {PLAIN_BLOCK_MESSAGE}"
            for lineno in gen_plain_block_lines(text)
        )
        problems.extend(
            f"{path}:{lineno}: {UNRENDERED_LITERAL_MESSAGE}: {found[:80]!r}"
            for lineno, found in lines
        )

    for problem in problems:
        print(problem)

    return 1 if problems else 0
