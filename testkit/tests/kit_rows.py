"""One invariant's row from a kit run, for the kit-catches tests."""

from __future__ import annotations

OUTSIDE = "outside"


def one_row(rows: list[tuple[str, str, str, str]]) -> tuple[str, str, str, str]:
    """The only row of a run on one invariant; ``outside`` when ``run_all`` left it out because the plugin has no such
    feature (the invariant raised ``NotApplicable``), as opposed to ``skip``, a check the kit could not run."""
    if not rows:
        return ("", "", OUTSIDE, "not in this plugin's contract")
    (row,) = rows
    return row
