#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``validate plugin NAME`` checks a plugin against every contract it implements; ``--kind`` narrows it."""

from __future__ import annotations

import json

import pytest
from mas.testkit import validate


def test_a_registered_name_is_checked_against_its_contract() -> None:
    assert validate.kinds_of("confined") == ["execute_sandbox"]
    assert validate.kinds_of("budget") == ["governance"]


def test_kind_narrows_and_must_match() -> None:
    assert validate.kinds_of("confined", ["execute_sandbox"]) == ["execute_sandbox"]
    with pytest.raises(SystemExit, match="registered as execute_sandbox"):
        validate.kinds_of("confined", ["governance"])
    with pytest.raises(SystemExit, match="no contract of kind"):
        validate.kinds_of("confined", ["nonsense"])


def test_an_unregistered_target_needs_a_kind() -> None:
    with pytest.raises(SystemExit, match="--kind"):
        validate.kinds_of("some.module:Thing")
    assert validate.kinds_of("some.module:Thing", ["governance"]) == ["governance"]
    with pytest.raises(SystemExit, match="no registered plugin"):
        validate.kinds_of("nonesuch")


def test_the_report_is_one_per_contract(capsys: pytest.CaptureFixture[str]) -> None:
    code = validate.main(["plugin", "budget", "--only", "GV-19", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["ok"] and [k["kind"] for k in out["kinds"]] == ["governance"]
