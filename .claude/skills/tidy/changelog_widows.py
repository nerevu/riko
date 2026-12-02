"""
Lists changelog bullets a short rewording would fit on one line fewer (a "widow").

Purpose: find bullets of any length in the unreleased section of ``docs/CHANGES.rst``
whose text overflows the 88-column width of one line fewer by only a few characters,
so a rewording that cuts that many characters saves a line. A flag is a cue to
reword; a bare re-wrap that moves words between lines is not a fix, so leave the
bullet as it is when no rewording fits. The overflow is estimated from the
bullet's text joined with single spaces; a real wrap can waste a few more columns.

Inputs: ``MAX_OVER`` (optional, default 20): flag a bullet whose overflow is at most
this many characters. Reads ``docs/CHANGES.rst`` from the repository root and stops at
the second version heading (``vX.Y.Z (``), the first released one.

Outputs: one line per flagged bullet: ``start-end: over=<chars> :: <last line>``, where
``over`` is how many characters a rewording must cut.

Origin: 2026-11-18 changelog audit (widow-line dimension); promoted to /tidy the
same day. 2026-12-02: measures the overflow past 88 columns of one line fewer instead
of the last line's length (a 24-character last-line limit flagged a four-word line).
"""

import argparse
import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_CHANGES = _ROOT / "docs" / "CHANGES.rst"
_VERSION = re.compile(r"^v\d+\.\d+\.\d+ \(")
_BULLET = re.compile(r"^\s*- ")
_WIDTH = 88


def _gen_bullets(lines: list[str]):
    """Yields each bullet's line indexes, its first line through its last."""
    current: list[int] | None = None

    for i, line in enumerate(lines):
        if _BULLET.match(line):
            if current is not None:
                yield current

            current = [i]
        elif current is not None and line.strip() and line[:1] == " ":
            current.append(i)
        elif current is not None:
            yield current
            current = None

    if current is not None:
        yield current


def main() -> None:
    parser = argparse.ArgumentParser(
        description="List bullets a rewording could shorten."
    )
    parser.add_argument("max_over", nargs="?", type=int, default=20)
    args = parser.parse_args()
    lines = _CHANGES.read_text().splitlines()
    heads = [i for i, line in enumerate(lines) if _VERSION.match(line)]
    end = heads[1] if len(heads) > 1 else len(lines)

    for bullet in _gen_bullets(lines[:end]):
        first, *rest = (lines[i] for i in bullet)
        text = " ".join([first.rstrip(), *(line.strip() for line in rest)])
        indent = len(rest[0]) - len(rest[0].lstrip()) if rest else 0
        over = len(text) - _WIDTH - (len(rest) - 1) * (_WIDTH - indent + 1)

        if rest and over <= args.max_over:
            span = f"{bullet[0] + 1}-{bullet[-1] + 1}"
            print(f"{span}: over={over} :: {rest[-1].strip()}")


if __name__ == "__main__":
    main()
