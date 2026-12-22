#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The default governance policy answers as the runtime did when it decided the profiles itself.

``data/policy_parity.json`` was written by the runtime before the policy moved to the ``policy`` plugin
(``policy_parity.py`` run on that tree): for every profile, ``block_destructive``, ``hitl_on_tool``, ingress profile and
declarative policy set, carried by no plugin, by ``sample_governance`` or by a plugin that does not read them, the
verdict of every call (with and without a human approval) and of every engine return. Policy name and reason are
compared byte for byte: they are in the golden runs.
"""

from __future__ import annotations

import json
from pathlib import Path

import policy_parity as parity

_GOLDEN = Path(__file__).parent / "data" / "policy_parity.json"


def _expand(table: dict) -> dict[str, dict[str, list[list[str]]]]:
    return {
        key: {side: [table["answers"][i] for i in rows] for side, rows in sides.items()}
        for key, sides in table["specs"].items()
    }


def test_every_verdict_is_the_one_the_runtime_gave() -> None:
    before = _expand(json.loads(_GOLDEN.read_text(encoding="utf-8")))
    after = _expand(parity.tabulate(parity.verdicts()))
    assert after.keys() == before.keys()
    changed = [(key, side) for key in before for side in before[key] if after[key][side] != before[key][side]]
    assert changed == []


def test_the_golden_strings_are_still_what_the_default_says() -> None:
    answers = {tuple(row) for row in json.loads(_GOLDEN.read_text(encoding="utf-8"))["answers"]}
    after = {
        tuple(row) for rows in _expand(parity.tabulate(parity.verdicts())).values() for r in rows.values() for row in r
    }
    assert after == answers
    flat = {text for row in answers for text in row}
    assert "block-destructive" in flat
    assert "permissive profile allows every engine response" in flat
    assert "action is non-destructive; the block-destructive policy only acts on destructive calls" in flat
