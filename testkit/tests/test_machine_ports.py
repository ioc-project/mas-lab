#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The declared ports of the machines are checked against the tables, and a spec brings its machines along."""

from __future__ import annotations

from mas.testkit import machines, verify
from mas.testkit.machines import ports

TABLES = {n: machines.get(n) for n in machines.NAMES}


def test_the_declared_ports_match_the_tables() -> None:
    assert ports.problems(TABLES) == []


def test_a_link_to_an_output_nobody_says_is_found(monkeypatch) -> None:
    monkeypatch.setattr(ports, "LINKS", (*ports.LINKS, (("timer_inbox", "nonsense"), ("host_flow", "msg"))))
    assert any("never says 'nonsense'" in p for p in ports.problems(TABLES))


def test_an_input_nobody_drives_is_found(monkeypatch) -> None:
    monkeypatch.setattr(ports, "LINKS", ports.LINKS[1:])  # host_flow.msg now has no source
    assert any("host_flow.msg" in p and "no machine drives it" in p for p in ports.problems(TABLES))


def test_an_input_declared_both_ways_is_found(monkeypatch) -> None:
    monkeypatch.setattr(ports, "EXTERNAL", {**ports.EXTERNAL, "host_flow": {**ports.EXTERNAL["host_flow"], "msg": "x"}})
    assert any("both linked and external" in p for p in ports.problems(TABLES))


def test_a_spec_brings_the_machines_of_its_plugins() -> None:
    spec = {"design_pattern": {"type": "react"}, "communication": {"receive_api": "inbox"}}
    plugins = [{**e, "state": "certified"} for e in verify.plugins_of(spec)]
    got = verify.machines({"plugins": plugins}, run=False)
    names = {p["name"] for p in got["parts"]}
    assert {"dp_scheduler", "dp_batch"} <= names
    assert got["problems"] == []
    assert {"from": "timer_inbox.message", "to": "host_flow.msg"} in got["links"] or "timer_inbox" not in names
