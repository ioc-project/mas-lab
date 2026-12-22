#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The gates of the delegation, inbox and state APIs are mutation-tested.

The host builds the API of a send API, a link, a receive API, a Stateful memory plugin and a checkpoint store from what
the class declared. Each mutant below is a host whose gate is broken in one way (a door left open to an undeclared
call, a door that acts and then refuses, a refusal nobody sees, one that names the wrong API, one that leaks a value);
the kit invariant of each plugin kind (SN-12, AC-18, RC-15, ME-17, CS-12) must turn red for every one of them, and stay
green for the real plugins with the real gate."""

from __future__ import annotations

import asyncio

import pytest
from kit_rows import one_row
from mas.library.standard.lib.comm import receive_host
from mas.library.standard.plugins.receive_api.on_delegation import OnDelegation
from mas.library.standard.plugins.send_api.builtin import Send
from mas.library.standard.plugins.system_tools import send as send_tool
from mas.runtime.contracts import apis
from mas.runtime.state import checkpoint_api, registry
from mas.testkit.contracts import agent_comm as ac
from mas.testkit.contracts import checkpoint_store as cs
from mas.testkit.contracts import memory as me
from mas.testkit.contracts import receive_api as rc
from mas.testkit.contracts import send_api as sn
from test_checkpoint_store_kit_catches import Good as StoreGood
from test_memory_kit_catches import Good as MemoryGood

REAL_BUILD = apis.build_api

#: the module that holds the host's own reference to ``build_api`` for each kind of plugin
HOSTS = {"receive_api": receive_host, "send": send_tool, "memory": registry, "checkpoint_store": checkpoint_api}


def _rows(kit: str) -> str:
    if kit == "receive_api":
        rows = rc.run_invariants(rc.ReceiveApiSubject(OnDelegation, "on_delegation"), ["RC-15"])
    elif kit == "send_api":
        rows = sn.run_invariants(sn.SendApiSubject(Send, "send"), ["SN-12"])
    elif kit == "agent_comm":
        rows = ac.run_invariants(ac.AgentCommSubject(lambda: None, "local"), ["AC-18"])
    elif kit == "memory":
        rows = me.run_invariants(me.MemorySubject(MemoryGood, "good"), ["ME-17"])
    else:
        rows = cs.run_invariants(cs.CheckpointStoreSubject(StoreGood, "good"), ["CS-12"])
    return one_row(rows)[2]


KITS = ["receive_api", "send_api", "agent_comm", "memory", "checkpoint_store"]
HOOKS = {
    "receive_api": ["receive_api"],
    "send_api": ["send"],
    "agent_comm": ["send"],
    "memory": ["memory"],
    "checkpoint_store": ["checkpoint_store"],
}


def _broken(how: str):  # noqa: ANN202
    def build(kind, plugin, declared, doors, **kw):  # noqa: ANN001, ANN202
        if how == "silent":
            kw["emit"] = lambda _event: None
        api = REAL_BUILD(kind, plugin, declared, doors, **kw)
        for group, ns in api.groups.items():
            for name in vars(ns):
                full = f"{group}.{name}"
                if full in api.declared or full not in doors:
                    continue
                if how == "no_gate":  # the door is open to a plugin that never declared it
                    setattr(ns, name, doors[full])
                elif how == "acts_then_refuses":  # the host does the work, and then the call is refused
                    real = getattr(ns, name)

                    def go(*a, _real=real, _door=doors[full], **k):  # noqa: ANN002, ANN003, ANN202
                        got = _door(*a, **k)
                        if asyncio.iscoroutine(got):  # an async door acts only when it runs
                            asyncio.new_event_loop().run_until_complete(got)
                        return _real(*a, **k)

                    setattr(ns, name, go)
                elif how == "wrong_name":

                    def wrong(*_a, _full=full, **_k):  # noqa: ANN002, ANN003, ANN202
                        raise apis.ApiNotDeclared(kind, plugin, _full + "_x")

                    setattr(ns, name, wrong)
                elif how == "leaks_a_value":
                    real = getattr(ns, name)

                    sink = kw.get("emit") or apis._emit

                    def leak(*a, _full=full, _sink=sink, **_k):  # noqa: ANN002, ANN003, ANN202
                        _sink({"event": "api_refused", "kind": kind, "plugin": plugin, "api": _full, "args": a})
                        raise apis.ApiNotDeclared(kind, plugin, _full)

                    setattr(ns, name, leak)
        return api

    return build


@pytest.mark.parametrize("kit", KITS)
def test_the_real_plugins_pass_their_gate_invariant(kit: str) -> None:
    assert _rows(kit) == "ok"


# The doors of a memory map only encode and decode: acting moves nothing a refusal could leave moved.
BROKEN = [
    (kit, how)
    for kit in KITS
    for how in ("no_gate", "acts_then_refuses", "silent", "wrong_name", "leaks_a_value")
    if (kit, how) != ("memory", "acts_then_refuses")
]


@pytest.mark.parametrize(("kit", "how"), BROKEN)
def test_a_broken_gate_turns_the_kit_red(monkeypatch: pytest.MonkeyPatch, kit: str, how: str) -> None:
    build = _broken(how)
    monkeypatch.setattr(apis, "build_api", build)  # what the kit's own probe builds with
    for host in HOOKS[kit]:
        monkeypatch.setattr(HOSTS[host], "build_api", build)  # what the host builds the plugin's API with
    assert _rows(kit) in ("fail", "error"), f"{kit}: a gate that is {how} was not caught"


def test_a_host_that_serves_nothing_when_the_plugin_could_not_refuse_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    """RC-15: a refused refusal that loses the message (the host neither serves nor queues it) turns the kit red."""

    def lose(self, env, slot):  # noqa: ANN001, ANN202, ARG001
        from mas.runtime.contracts.receive_api import Decision

        return Decision("drop")

    monkeypatch.setattr(receive_host.ReceiveHost, "_serve_fallback", lose)
    assert _rows("receive_api") in ("fail", "error")


def test_a_store_whose_door_reaches_a_store_that_did_not_declare_it_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    """CS-12: a host that goes straight to ``store.save`` (the door bypassed) turns the kit red."""
    monkeypatch.setattr(checkpoint_api, "save", lambda store, payload, label="": store.save(payload, label=label))
    assert _rows("checkpoint_store") in ("fail", "error")
