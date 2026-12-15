"""
Smoke-tests leads.py with a stub in place of each lead script.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/skills/tidy/test_leads.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import leads as leads_module


def test_main_prints_each_lead_for_the_touched_paths(tmp_path, capsys, monkeypatch):
    stub = tmp_path / ".claude" / "lead.py"
    stub.parent.mkdir()
    stub.write_text("import sys\nprint(' '.join(sys.argv[1:]))\n")
    prefixes = {name: [sys.executable, str(stub)] for name in leads_module.LEAD_NAMES}
    monkeypatch.setattr(leads_module, "build_lead_prefixes", lambda _: prefixes)
    diff_file = tmp_path / ".claude" / "tidy-scope.diff"
    touched = ["a.py", "tests/unit/test_a.py"]
    argv = ["--diff-file", str(diff_file), "--base", "HEAD", *touched]

    assert leads_module.main(argv) == 0
    out = capsys.readouterr().out
    leads = out.split("--- lint\n", 1)[1]
    assert out.startswith("--- lint\n")
    assert "lint --terms --literals --docstrings --bindings --tests --helpers" in leads
    assert "--- neighborhood\n" in leads
    assert "--context 2" in leads.split("--- neighborhood\n")[1]
    assert "--- mistake_scan\n" in leads
    helper_lead = leads.split("--- helper_order\n")[1].split("--- reuse_scan\n")[0]
    assert f"helper_order.py --diff-file {diff_file}" in helper_lead
    reuse_lead = leads.split("--- reuse_scan\n")[1].split("--- reuse_shapes\n")[0]
    assert "--diff-file" in reuse_lead
    precedent_lead = leads.split("--- precedent_scan\n")[1].split("--- simplify")[0]
    assert f"precedent_scan.py --diff-file {diff_file}" in precedent_lead
    simplify_lead = leads.split("--- simplify_scan\n")[1]
    assert f"simplify_scan.py --diff-file {diff_file}" in simplify_lead
    assert "--tests" in reuse_lead
    assert "--shapes" not in reuse_lead
    shapes_lead = leads.split("--- reuse_shapes\n")[1]
    assert "reuse_scan.py --diff-file" in shapes_lead
    assert "--tests --shapes" in shapes_lead
    assert "--files tests/unit/test_a.py" in leads.split("--- overlap_scan\n")[1]
    assert "--- heading_drift" not in leads
    assert f"--diff-file {diff_file} --tests" in reuse_lead
