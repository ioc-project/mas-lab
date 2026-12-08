#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An agent's ``spec.turn_end`` names a turn_end plugin; compile runs the plugin's ``check`` against what every agent
of the MAS reaches."""

from __future__ import annotations

from typing import Any

import pytest
from mas.ctl.manifest.agency_groups import expand_agency_groups
from mas.ctl.manifest.mas_agent_merge import compile_agent_spec
from mas.ctl.manifest.spec_bindings import SpecBindingError, validate_agent_spec_bindings
from mas.runtime.boundary.turn_end import TurnEndError

IDS = ["a1", "a2", "a3"]
RING = {"kind": "ring", "params": {"directed": True}}
PASS = {"call": "send", "with": {"end": True}}


def _mas(**spec: Any) -> dict[str, Any]:
    return {
        "apiVersion": "mas/v1",
        "kind": "MAS",
        "metadata": {"name": "m"},
        "spec": {"agency": {"agents": [{"id": i, "ref": f"./{i}.yaml"} for i in IDS]}, **spec},
    }


def _te(**params: Any) -> dict[str, Any]:
    """An agent's own ``turn_end``."""
    return {"turn_end": {"params": {"end": PASS, **params}}}


def _compiled(mas: dict[str, Any], agent: str, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    out = {"kind": "Agent", "metadata": {"name": agent}, "spec": spec or {}}
    compile_agent_spec(out, mas["spec"]["workflow"], agent_id=agent, mas=mas)
    return out["spec"]


def test_a_cycle_without_a_bound_is_refused() -> None:
    with pytest.raises(TurnEndError, match="round a1 -> a2 -> a3 -> a1 with no bound"):
        _compiled(expand_agency_groups(_mas(topology=RING)), "a1", _te())


@pytest.mark.parametrize("topology", ["ring", "full_mesh", "star"])
def test_an_agent_with_several_next_agents_is_refused(topology: str) -> None:
    kind = {"kind": "ring"} if topology == "ring" else topology  # an undirected ring: two neighbours
    with pytest.raises(TurnEndError, match="'a1': turn_end end calls send with no to and the agent reaches"):
        _compiled(expand_agency_groups(_mas(topology=kind)), "a1", _te(max_turns=3))


def test_an_agents_turn_end_is_kept_as_it_is_and_its_send_has_one_address_in_a_ring() -> None:
    mas = expand_agency_groups(_mas(topology=RING))
    entry = _compiled(mas, "a1", _te(max_turns=6))
    assert entry["turn_end"] == {"params": {"end": PASS, "max_turns": 6}}
    assert {"id": "a2", "delegate": False} in entry["communication"]["peers"]
    validate_agent_spec_bindings(entry)  # one next agent: the send has one address


def test_a_chain_needs_no_bound() -> None:
    mas = expand_agency_groups(_mas(topology="pipeline"))
    for agent in IDS:
        validate_agent_spec_bindings(_compiled(mas, agent, _te()))  # the last agent reaches no one: it names no one


@pytest.mark.parametrize(
    ("binding", "needle"),
    [
        ({"params": {"end": "send"}}, "turn_end end is"),
        ({"params": {"error": {"call": "raise"}}}, "not a tool of the agent's send APIs"),
        ({"params": {"end": {"call": "send", "with": {"end": True}}}}, "'send', which is not a tool"),  # none offered
        ({"params": {"end": {"call": "send", "with": {"to": "a2"}}}}, "must end the turn"),
        ({"type": "nowhere"}, "not an installed turn_end plugin"),
        ({"type": "default", "extra": 1}, "unknown field"),
    ],
)
def test_a_turn_end_that_does_not_fit_is_refused(binding: dict, needle: str) -> None:
    sends = {"communication": {"send_api": ["send"]}} if "'send'" not in needle else {}
    with pytest.raises(SpecBindingError, match=needle):
        validate_agent_spec_bindings({"turn_end": binding, **sends})


def test_an_agent_with_a_turn_end_runs_its_turns_in_the_inbox_unless_it_names_a_receive_api() -> None:
    from mas.ctl.session.receive_api import receive_binding

    mas = expand_agency_groups(_mas(topology=RING))
    spec = _compiled(mas, "a1", _te(max_turns=6))
    assert receive_binding({"spec": spec}) == {"type": "inbox", "params": {"merge": "per_message"}}
    spec["communication"]["receive_api"] = {"type": "inbox"}
    assert receive_binding({"spec": spec}) == {"type": "inbox"}
    assert receive_binding({"spec": {}}) is None


def test_the_checked_view_counts_the_groups_the_run_offers() -> None:
    from mas.ctl.manifest.mas_agent_merge import mas_reach

    mas = _mas(topology={"kind": "pipeline"})
    mas["spec"]["agency"]["groups"] = {"all": ["a1", "a2", "a3"]}
    # a1 reaches a2 only as a peer, and sees the group it belongs to: two addresses, so a send with no ``to`` is refused
    assert "all" in mas_reach(expand_agency_groups(mas))["a1"].addresses


def test_what_a_request_says_to_the_user_goes_back_by_the_endpoint_it_came_in_by() -> None:
    from mas.ctl.executor.stacks import ChainHandles
    from mas.library.standard.lib.comm.headers import merge_headers
    from mas.library.standard.lib.comm.message import message_envelope
    from mas.runtime.boundary.turn_end import build_turn_end

    handles = ChainHandles()
    a1 = handles.inbox_host("a1", lambda *args: "", "s1")
    a2 = handles.host_of("a2")
    a1.bind("a1", "s1", lambda text: "a1 says")
    a2.bind("a2", "s1", lambda text: handles.answer("user", "a2", text))  # a2 sends its answer to ``user``

    def hand_on(name: str, args: dict[str, Any], headers: Any = None) -> Any:  # a1's turn end: on to a2
        env, _ = message_envelope(
            sender="a1",
            recipient="a2",
            body=args["message"],
            session="s1",
            intent="inform",
            headers=merge_headers(None),
        )
        return a2.put(env)

    a1.set_turn_end(
        "a1", build_turn_end({"params": {"end": {"call": "send", "with": {"to": "a2", "end": True}}}}), call=hand_on
    )
    a1.run_request("a1", "s1", "go", ingress="user:bob")
    handles.answer("user", "a2", "no request")
    assert handles.answers == [("user:bob", "a2", "a1 says"), ("user", "a2", "no request")]
