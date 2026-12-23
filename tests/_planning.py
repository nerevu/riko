# vim: sw=4:ts=4:expandtab
"""Provides planning fixtures shared by the planning and forward-track tests."""

from __future__ import annotations

from datetime import date

DAY1, DAY2, DAY3 = date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3)
TODAY = date(2026, 6, 1)
LANDED = {"landed": DAY1}
REPO_WAIT = {"repo": "a/b"}

RENDER_TEXT = """## Areas

**core: Core work.** Context.

## Lanes

**tidy: Tidy lane.** Context.

### R20: First phase

**R20.q: A question.** Prose.

### R21: Second phase

**R20: needs the base.** Detail.

### M20: Preview
"""

RENDER_PLANS = {
    "plan": {
        "phases": {
            "R20": {
                "area": "core",
                "doc": "plan.md",
                "slices": [{"id": "a", "landed": DAY1}, {"id": "b"}],
                "decisions": [{"id": "q"}],
            },
            "R21": {"area": "core", "doc": "plan.md", "blocked_by": ["R20"]},
            "P20": {"doc": "../tracker.md", "scheduled_after": ["R21"]},
        },
        "milestones": {
            "M20": {"doc": "plan.md", "blocked_by": ["R21"], "proposed": True}
        },
        "lanes": {
            "tidy": {
                "owner": "user",
                "trigger": "weekly",
                "slices": [{"id": "D1", "lands_with": ["R21"]}],
            }
        },
    },
    "stream": {"slices": [{"id": "S1", "lands_with": ["R21"]}]},
}

RENDER_DOCS = {
    "plan.md": RENDER_TEXT,
    "../tracker.md": "### P20: Track item\n",
    "stream.md": "**S1: Local slice.** Prose.\n",
}
