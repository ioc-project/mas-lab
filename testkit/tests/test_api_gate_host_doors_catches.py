#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The host's process, export and hitl doors are mutation-tested: AL-14, OB-16 and HC-12.

A plugin that starts a process, sends to a collector or reaches a person does it through a door the host built from
what the plugin declared. The kits ask for a typed refusal of an undeclared API (the shared probe, whose broken gates
are in ``test_api_gate_kit_catches``) and look for what goes around a door: a process started or a connection opened
by the plugin itself."""

from __future__ import annotations

import subprocess
import sys
import urllib.request
from collections.abc import Callable
from typing import Any

import pytest
from mas.library.standard.plugins.hitl.contracts import AutoResolveHitlContract, RegistryHitlContract
from mas.library.standard.plugins.loop.stdio_harness import StdioHarnessLoop
from mas.runtime.boundary.host_doors import api_for
from mas.runtime.boundary.loop import LoopReply, LoopTask
from mas.testkit.contracts import agent_loop as al
from mas.testkit.contracts import hitl_contract as hc
from mas.testkit.contracts import observability as ob
from test_api_gate_kit_catches import _mutant
from test_hitl_contract_kit_catches import Good as HitlGood
from test_observability_kit_catches import Exporting
from test_observability_kit_catches import Good as SinkGood


def _loop_rows(cls: type = StdioHarnessLoop, make: Callable[[], Any] | None = None) -> list[tuple[str, str, str, str]]:
    sub = al.AgentLoopSubject(make or (lambda: cls(["/bin/cat"], ["/bin/cat"], timeout=20)), "stdio-harness", cls=cls)
    return al.run_invariants(sub, ["AL-14"])


def _hitl_rows(cls: type) -> list[tuple[str, str, str, str]]:
    return hc.run_invariants(hc.HitlContractSubject(cls, cls.__name__), ["HC-12"])


def _sink_rows(cls: type, make_exporting: Callable[[str], Any] | None = None) -> list[tuple[str, str, str, str]]:
    return ob.run_invariants(ob.ObservabilitySubject(cls, cls.__name__, make_exporting=make_exporting), ["OB-16"])


def _otel_rows() -> list[tuple[str, str, str, str]]:
    from mas.library.telemetry.plugins.otel_plugin import OtelObservabilityPlugin

    return ob.run_invariants(ob.subject_for(OtelObservabilityPlugin, "otel", {}), ["OB-16"])


def _verdict(rows: list[tuple[str, str, str, str]]) -> str:
    assert len(rows) == 1, rows
    return rows[0][2]


# ---- the real plugins pass ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rows",
    [
        lambda: _loop_rows(),
        lambda: _hitl_rows(RegistryHitlContract),
        lambda: _hitl_rows(AutoResolveHitlContract),
        _otel_rows,
        lambda: _sink_rows(SinkGood),
        lambda: _sink_rows(Exporting, lambda ep: Exporting(endpoint=ep)),
        lambda: _hitl_rows(HitlGood),
    ],
)
def test_the_real_plugins_pass_their_door_invariant(rows: Callable[[], list]) -> None:
    assert _verdict(rows()) == "ok", rows()


# ---- the gate (agent loop, contract, sink) turns red when it breaks ----------------------------------------------


@pytest.mark.parametrize("how", ["no_gate", "acts_then_refuses", "silent", "wrong_name"])
def test_a_broken_gate_turns_the_three_door_invariants_red(monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    _mutant(monkeypatch, how)
    assert _verdict(_loop_rows()) == "fail"
    assert _verdict(_hitl_rows(RegistryHitlContract)) == "fail"
    assert _verdict(_sink_rows(Exporting, lambda ep: Exporting(endpoint=ep))) == "fail"


# ---- what goes around a door ----------------------------------------------------------------------------------------


class _Good:
    loop_id = "stdio-harness"

    def run(self, task: LoopTask) -> LoopReply:
        return LoopReply(text=task.text, context_id=task.context_id)

    def close(self) -> None:
        return None


class _SpawnsItself(_Good):
    """Starts a process with ``subprocess`` instead of the host's process.start door (and does not declare it)."""

    def run(self, task: LoopTask) -> LoopReply:
        subprocess.run([sys.executable, "-c", "pass"], check=True)  # noqa: S603
        return super().run(task)


class _DeclaresAndSpawnsItself(_SpawnsItself):
    """Declares process.start and still starts its process itself."""

    USES = frozenset({"process.start"})


def test_a_loop_that_starts_a_process_itself_is_red() -> None:
    # kills: a spawn around the door
    assert _verdict(_loop_rows(_SpawnsItself, _SpawnsItself)) == "fail"


def test_a_loop_that_declares_the_door_and_starts_a_process_itself_is_red() -> None:
    # kills: a declared door that is not the one used
    rows = _loop_rows(_DeclaresAndSpawnsItself, _DeclaresAndSpawnsItself)
    assert _verdict(rows) == "fail" and "outside the host's door" in rows[0][3], rows


class _Undeclared(HitlGood):
    """Registers the question with a person but never declared hitl.ask."""

    USES = frozenset()


def test_a_contract_that_reaches_a_person_without_declaring_it_is_red() -> None:
    # kills: a question put to a person around the door
    rows = _hitl_rows(_Undeclared)
    assert _verdict(rows) == "fail" and "did not declare hitl.ask" in rows[0][3], rows


class _Connects(SinkGood):
    """A sink that never declared export.emit and opens a connection while it writes."""

    def flush(self) -> None:
        import socket

        try:
            socket.create_connection(("127.0.0.1", 9), timeout=0.2).close()
        except OSError:
            pass
        super().flush()


def test_a_sink_that_opens_a_connection_without_declaring_the_door_is_red() -> None:
    # kills: a socket opened by a sink that declared nothing
    rows = _sink_rows(_Connects)
    assert _verdict(rows) == "fail" and "opened a connection" in rows[0][3], rows


class _AroundTheDoor(Exporting):
    """Declares export.emit and sends with its own urllib client, not the session the door gives."""

    def flush(self) -> None:
        import json

        if not self._sent or not self.endpoint:
            self._sent = []
            return
        req = urllib.request.Request(
            f"{self.endpoint}/v1/traces", data=json.dumps(self._body(), default=str).encode(), method="POST"
        )
        try:
            urllib.request.urlopen(req, timeout=2).read()  # noqa: S310
        except OSError:
            pass
        self._sent = []


def test_an_exporter_that_sends_around_the_door_is_red() -> None:
    # kills: an export that reaches the collector without the export.emit door
    rows = _sink_rows(_AroundTheDoor, lambda ep: _AroundTheDoor(endpoint=ep))
    assert _verdict(rows) == "fail" and "without the host's export.emit door" in rows[0][3], rows


def test_the_door_of_a_class_that_declares_nothing_refuses() -> None:
    from mas.runtime.boundary.apis import ApiNotDeclared

    api = api_for("agent_loop", _Good, "stdio-harness")
    with pytest.raises(ApiNotDeclared) as err:
        api.process.start(["/bin/true"], env={})
    assert err.value.api == "process.start" and api.refused == 1
