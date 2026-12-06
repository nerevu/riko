"""
Smoke-tests owner_grep.py's paragraph labels, ranking, and slice prose links.

Run after editing owner_grep.py:

    uv run --active --no-sync pytest .claude/skills/triage/test_owner_grep.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import owner_grep

_SEQUENCE = """\
# Sequence

### R7: Publish

**R7.add: Fan-in works.** Branch buffer is bounded.

Unrelated paragraph.
"""

_TOPICAL = """\
## Storage

**object-storage: Buckets.** A buffer for buckets.
"""

_TOML = """\
[[slices]]
id = "other"

[[slices]]
id = "object-storage"
blocked_by = ["R11"]
"""


def _tree(root: Path) -> Path:
    plans = root / "_docs" / "gameplans"
    plans.mkdir(parents=True)
    (plans / "implementation-sequence.md").write_text(_SEQUENCE)
    (plans / "connectors.md").write_text(_TOPICAL)
    (plans / "connectors.toml").write_text(_TOML)
    return root


def test_report_labels_ranks_and_links(tmp_path, capsys):
    root = _tree(tmp_path)
    terms = ["fan-in", "buffer", "object-storage"]
    status = owner_grep.main([*terms, "--root", str(root)])
    out = capsys.readouterr().out
    blocks = out.split("\n-- ")[1:]
    assert status == 0
    assert "R7: Publish > R7.add: Fan-in works." in blocks[0]
    assert "terms: buffer, fan-in" in blocks[0]
    assert "connectors.md:3" in blocks[1]
    assert "slice object-storage (prose: _docs/gameplans/connectors.md:3)" in out
    assert "Unrelated" not in out


def test_no_hits_exits_one(tmp_path, capsys):
    root = _tree(tmp_path)
    assert owner_grep.main(["nothing-matches-this", "--root", str(root)]) == 1
    assert "'nothing-matches-this': no hits" in capsys.readouterr().out
