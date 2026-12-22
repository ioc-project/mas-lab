from types import SimpleNamespace

from mas.library.standard.plugins.design_patterns.linear import DeterministicLinearPlugin
from mas.library.standard.plugins.design_patterns.parallel import (
    DeterministicParallelPlugin,
)
from mas.library.standard.plugins.design_patterns.single import DeterministicSingleAgentPlugin
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.kernel.state import DpState
from mas.runtime.machines.design_pattern.decision import Turn
from mas.runtime.schema.egress import RequestCtxAssembly
from mas.runtime.schema.ingress import OperatorSteerReceived


def _participants(agent_spec: dict, *, agent_id: str = "") -> list[str]:
    config = KernelConfig(agent_spec=agent_spec, agent_id=agent_id)
    return DeterministicParallelPlugin()._participants_from_spec(config)


def test_participants_follow_this_agents_delegates_to() -> None:
    spec = {"communication": {"peers": ["flights", "hotels", "verifier"]}}
    assert _participants(spec, agent_id="planner") == ["flights", "hotels", "verifier"]
    assert _participants(spec) == ["flights", "hotels", "verifier"]  # the spec is the agent's own


def test_a_topology_neighbour_is_a_participant_when_nothing_is_delegated_to() -> None:
    topology_only = {"communication": {"peers": [{"id": "a", "delegate": False}, {"id": "b", "delegate": False}]}}
    assert _participants(topology_only, agent_id="orch") == ["a", "b"]
    mixed = {"communication": {"peers": [{"id": "a"}, {"id": "b", "delegate": False}]}}
    assert _participants(mixed, agent_id="orch") == ["a"]  # delegation targets still win


def test_empty_delegates_to_is_nobody_not_participants_or_other_nodes() -> None:
    assert _participants({"communication": {"peers": []}}) == []

    assert _participants({"communication": {"peers": []}}) == []

    assert (
        _participants(
            {
                "communication": {"peers": []},
                "agency": {
                    "agents": [
                        {"id": "lead"},
                        {"id": "analyst"},
                        {"id": "verifier"},
                    ]
                },
            }
        )
        == []
    )


def test_participants_ignore_a_non_dict_spec() -> None:
    assert DeterministicLinearPlugin()._participants_from_spec(SimpleNamespace(agent_spec="nope", agent_id="")) == []


def test_entry_and_pattern_share_an_empty_list() -> None:
    from mas.library.standard.lib.comm.delegation_policy import delegation_targets

    nodes_only = {"communication": {"peers": []}}
    listed = {"communication": {"peers": []}}
    for spec in (nodes_only, listed):
        config = KernelConfig(agent_spec=spec, agent_id="mod")
        peers = DeterministicLinearPlugin()._participants_from_spec(config)
        assert peers == []
        assert delegation_targets({"spec": spec}, agent_id="mod") == peers


def test_a_helper_never_lists_itself_or_the_entry_agent() -> None:
    spec = {"communication": {"peers": []}}
    config = KernelConfig(agent_spec=spec, agent_id="solo")
    assert DeterministicLinearPlugin()._participants_from_spec(config) == []
    config = KernelConfig(agent_spec=spec, agent_id="a")
    assert DeterministicLinearPlugin()._participants_from_spec(config) == []


def test_an_agents_leftover_tools_are_its_own_peers() -> None:
    spec = {"communication": {"peers": ["analyst", "verifier"]}}
    assert _participants(spec, agent_id="moderator") == ["analyst", "verifier"]


def test_deterministic_patterns_apply_operator_steer() -> None:
    event = OperatorSteerReceived(steer_id="steer-1", context_text="go")
    for plugin in (
        DeterministicLinearPlugin(),
        DeterministicParallelPlugin(),
        DeterministicSingleAgentPlugin(),
    ):
        kernel = RuntimeKernel(plugin=plugin)
        out = kernel.transition(event)
        assert kernel.q.dp is DpState.CTX_BUILD, plugin.plugin_id
        assert isinstance(out.egress[-1], RequestCtxAssembly), plugin.plugin_id
        assert out.egress[-1].collect_id == "steer-1"
        assert plugin._state(kernel.q.dp_data).original_task == "go"
        assert plugin.STEER_MODES == frozenset({"after"})


def _cfg(spec: dict, agent_id: str = "") -> KernelConfig:
    return KernelConfig(agent_spec=spec, agent_id=agent_id)


def test_a_kernel_without_an_agent_id_still_reads_its_own_peers() -> None:
    spec = {"communication": {"peers": ["b"]}}
    assert DeterministicLinearPlugin()._participants_from_spec(_cfg(spec)) == ["b"]


def test_delegation_style_none_does_not_empty_a_patterns_next_hop() -> None:
    spec = {
        "behavior": {"delegation_style": "none"},
        "communication": {"peers": ["b"]},
    }
    assert DeterministicLinearPlugin()._participants_from_spec(_cfg(spec, "a")) == ["b"]


def test_a_node_is_found_by_its_id_or_its_agent() -> None:
    spec = {"communication": {"peers": ["bob"]}}
    plugin = DeterministicLinearPlugin()
    assert plugin._participants_from_spec(_cfg(spec, "n1")) == ["bob"]
    assert plugin._participants_from_spec(_cfg(spec, "alice")) == ["bob"]


def test_no_participants_warns(caplog) -> None:
    import logging

    with caplog.at_level(logging.WARNING):
        DeterministicLinearPlugin()._no_participants()
    assert "no participants" in caplog.text


def _group_spec(**params: str) -> dict:
    return {
        "communication": {"peers": ["w1", "w2"], "groups": {"workers": ["w1", "w2"]}},
        "design_pattern": {"type": "deterministic_parallel", "params": params},
    }


def test_deterministic_parallel_addresses_a_group_with_one_send_to_its_name() -> None:
    from mas.runtime.kernel.state import RunLedger

    cfg = _cfg(_group_spec(group="workers"), "mod")
    plugin = DeterministicParallelPlugin()
    assert plugin._participants_from_spec(cfg) == ["workers"]
    data: dict = {}
    plugin._start(data, plugin._participants_from_spec(cfg), "question")
    _, decision = plugin.decide(Turn(data, RunLedger(), cfg))
    # the sender's communication pattern for the group decides who receives it; the pattern only names the group
    (spec,) = decision.specs
    assert (spec.tool_name, spec.tool_arguments) == ("send", {"to": "workers", "message": "question"})


def test_without_a_group_the_task_still_goes_to_every_peer_and_an_unaddressable_group_is_nobody() -> None:
    from mas.runtime.kernel.state import RunLedger

    plain = _cfg({"communication": {"peers": ["w1", "w2"]}}, "mod")
    plugin = DeterministicParallelPlugin()
    data: dict = {}
    plugin._start(data, plugin._participants_from_spec(plain), "q")
    _, decision = plugin.decide(Turn(data, RunLedger(), plain))
    assert sorted(spec.tool_name for spec in decision.specs) == ["delegate_to_w1", "delegate_to_w2"]
    ghost = _cfg(_group_spec(group="ghost"), "mod")
    assert DeterministicParallelPlugin()._participants_from_spec(ghost) == []


def test_the_group_reply_is_what_the_one_send_returned() -> None:
    from mas.runtime.kernel.state import RunEvent, RunLedger

    cfg = _cfg(_group_spec(group="workers"), "mod")
    plugin, run, data = DeterministicParallelPlugin(), RunLedger(), {}
    plugin._start(data, ["workers"], "question")
    data, _ = plugin.decide(Turn(data, run, cfg))  # the send
    run.append(
        RunEvent(
            correlation_id=1,
            response_kind="TOOL_RESULT",
            next_step="STOP",
            text="[w1] a\n[w2] b",
            tool_name="send",
            seq=1,
        )
    )
    _, decision = plugin.decide(Turn(data, run, cfg))
    assert decision.response.content == "[w1] a\n[w2] b"
