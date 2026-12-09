"""
Screenshots the generated forward-track page in headless Chrome.

Purpose: check the progress page's layout (areas, cards, wires) without a browser
session. The generated page has no doctype, so Chrome would render it in quirks mode;
this wraps it first.

Inputs: --page (default output/forward-track.html), --width (default 1400), --height
(default 3000), --crop TOP:HEIGHT (optional, a horizontal band via macOS sips),
--element ID (optional: hide everything but that element, e.g. ``area-ecosystem`` or
``gates``, so it renders alone at the top with its wires redrawn), --out (a folder;
default a fresh mktemp -d folder).

Outputs: <out>/page.html (the wrapped page), <out>/shot.png, and <out>/crop.png with
--crop; prints each written path.

Origin: 2026-12-08, from the hand-run Chrome screenshots of the forward-track wire
and grid fixes (about ten runs in one session); promoted 2026-12-09. --element folded
in 2026-12-11 from four hand-built isolation runs while fixing a bent arrow's spacing.

Run after ``manage codegen --progress``:

    python .claude/skills/wrapup/shot_progress.py --crop 0:900
    python .claude/skills/wrapup/shot_progress.py --element area-ecosystem --height 900
"""

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
_SIPS = "/usr/bin/sips"
_DOCTYPE = '<!doctype html><html><head><meta charset="utf-8"></head><body>'
_ISOLATE = """<script>
let node = document.getElementById(%s);
while (node && node !== document.body) {
  for (const sib of node.parentElement.children)
    if (sib !== node && !sib.classList.contains('wires')) sib.style.display = 'none';
  node = node.parentElement;
}
</script>"""


def main() -> None:
    """Writes the wrapped page and its screenshot, then prints their paths."""
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--page", type=Path, default=Path("output/forward-track.html"))
    parser.add_argument("--width", type=int, default=1400)
    parser.add_argument("--height", type=int, default=3000)
    parser.add_argument("--crop")
    parser.add_argument("--element")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    out = args.out or Path(tempfile.mkdtemp(prefix="shot."))
    out.mkdir(parents=True, exist_ok=True)
    page = out / "page.html"
    isolate = "" if args.element is None else _ISOLATE % json.dumps(args.element)
    page.write_text(f"{_DOCTYPE}{args.page.read_text()}{isolate}</body></html>")
    shot = out / "shot.png"
    subprocess.run(
        [
            _CHROME,
            "--headless",
            "--disable-gpu",
            "--hide-scrollbars",
            "--virtual-time-budget=3000",
            f"--window-size={args.width},{args.height}",
            f"--screenshot={shot}",
            page.as_uri(),
        ],
        check=True,
        capture_output=True,
    )
    written = [page, shot]
    if args.crop:
        top, height = args.crop.split(":")
        # sips reads a 0 offset as "none" and center-crops; 1 keeps the band at the top
        top = str(max(int(top), 1))
        crop = out / "crop.png"
        subprocess.run(
            [
                _SIPS,
                "--cropOffset",
                top,
                "0",
                "--cropToHeightWidth",
                height,
                str(args.width),
                str(shot),
                "--out",
                str(crop),
            ],
            check=True,
            capture_output=True,
        )
        written.append(crop)
    print(*written, sep="\n")


if __name__ == "__main__":
    main()
