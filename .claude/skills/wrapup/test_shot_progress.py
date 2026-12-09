"""
Tests shot_progress.py with subprocess.run stubbed, so Chrome and sips are not needed.

Run after editing shot_progress.py:

    uv run --active --no-sync pytest .claude/skills/wrapup/test_shot_progress.py \\
        --no-cov
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import shot_progress


@pytest.fixture
def commands(monkeypatch):
    calls = []
    stub = lambda cmd, **_: calls.append(cmd)
    monkeypatch.setattr(shot_progress.subprocess, "run", stub)
    return calls


def _main(monkeypatch, tmp_path, *args):
    page = tmp_path / "forward-track.html"
    page.write_text("<div>lanes</div>")
    out = tmp_path / "out"
    argv = ["shot_progress.py", "--page", str(page), "--out", str(out), *args]
    monkeypatch.setattr(sys, "argv", argv)
    shot_progress.main()
    return out


def test_wraps_the_page_and_screenshots_it(commands, monkeypatch, tmp_path, capsys):
    out = _main(monkeypatch, tmp_path, "--width", "800", "--height", "600")
    wrapped = (out / "page.html").read_text()
    assert wrapped.startswith("<!doctype html>")
    assert wrapped.endswith("<div>lanes</div></body></html>")
    [chrome] = commands
    assert chrome[0] == shot_progress._CHROME
    assert "--window-size=800,600" in chrome
    assert f"--screenshot={out / 'shot.png'}" in chrome
    assert chrome[-1] == (out / "page.html").as_uri()
    written = [str(out / "page.html"), str(out / "shot.png")]
    assert capsys.readouterr().out.split() == written


@pytest.mark.parametrize(("top", "offset"), [("100", "100"), ("0", "1")])
def test_crop_cuts_a_band_with_sips(
    commands, monkeypatch, tmp_path, capsys, top, offset
):
    out = _main(monkeypatch, tmp_path, "--crop", f"{top}:250")
    [_, sips] = commands
    shot, crop = out / "shot.png", out / "crop.png"
    band = ["--cropOffset", offset, "0", "--cropToHeightWidth", "250", "1400"]
    assert sips == [shot_progress._SIPS, *band, str(shot), "--out", str(crop)]
    assert capsys.readouterr().out.split()[-1] == str(crop)


def test_element_hides_everything_else(commands, monkeypatch, tmp_path):
    out = _main(monkeypatch, tmp_path, "--element", "area-ecosystem")
    wrapped = (out / "page.html").read_text()
    assert 'document.getElementById("area-ecosystem")' in wrapped
    assert wrapped.endswith("</script></body></html>")
