"""
Prints every doctest example (source -> want) of the doctest containing each line.

Usage:
    uv run --active --no-sync python .claude/skills/audit-tests/dump_doctests.py \\
        PATH:LINE ...

Purpose: settle /audit-tests doctest-args, doctest-raises, and doctest-balance leads
in one call instead of opening each docstring.
Inputs: ``riko/x.py:N`` targets; each path is imported as a dotted module, so run
from the repository root.
Outputs: per target, a ``=====`` header naming the doctest, then each example's
source, its expected output, and any expected exception. The doctest is the one
whose docstring spans the line; when none does, the one starting nearest the line
(within ``MAX_DISTANCE`` lines); ``??`` when neither exists.
Origin: 2026-11-12 /audit-tests (whole suite), subagent script (promoted 2026-12-02).
"""

from __future__ import annotations

import doctest
import importlib
import sys
from pathlib import Path

MAX_DISTANCE = 40


def get_span(test: doctest.DocTest) -> tuple[int, int]:
    start = (test.lineno or 0) + 1
    return start, start + (test.docstring or "").count("\n")


def find_doctest(path: str, line: int) -> doctest.DocTest | None:
    name = ".".join(Path(path).with_suffix("").parts)
    tests = [
        test
        for test in doctest.DocTestFinder().find(importlib.import_module(name))
        if test.lineno is not None and test.examples
    ]

    containing = [
        test for test in tests if get_span(test)[0] <= line <= get_span(test)[1]
    ]

    if containing:
        best = max(containing, key=lambda test: get_span(test)[0])
    else:
        near = [test for test in tests if abs(get_span(test)[0] - line) <= MAX_DISTANCE]
        best = min(near, key=lambda test: abs(get_span(test)[0] - line), default=None)

    return best


def format_example(example: doctest.Example) -> str:
    source = example.source.strip().replace("\n", "\n  ... ")
    want = (example.want.strip() or "<none>")[:160].replace("\n", " | ")
    exc = f"EXC:{example.exc_msg.strip()[:100]}" if example.exc_msg else ""
    return f"  >>> {source}\n     -> {want} {exc}".rstrip()


def main(targets: list[str]) -> None:
    for target in targets:
        path, line = target.rsplit(":", 1)
        best = find_doctest(path, int(line))
        print(f"===== {target} {best.name if best else '??'}")

        for example in best.examples if best else []:
            print(format_example(example))


if __name__ == "__main__":
    main(sys.argv[1:])
