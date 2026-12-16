#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Plugin cards declare maps; the kernel owns usage and roster."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.state.accounting import ACCOUNTING_MAP, Accounting
from mas.runtime.state.declarations import map_findings
from mas.runtime.state.kernel_maps import KERNEL_MAPS, ROSTER_MAP, USAGE_MAP, fill_roster


def _card(urn: str, *, publishes: tuple[str, ...] = (), reads: tuple[str, ...] = ()) -> SimpleNamespace:
    return SimpleNamespace(
        urn=urn,
        attributes={"effects": {"writes": [f".state.{n}" for n in publishes], "reads": [f".state.{n}" for n in reads]}},
    )


def test_a_read_needs_an_enabled_publisher_and_the_error_names_one() -> None:
    reader = _card("mas.gov.reader", reads=("seen",))
    publisher = _card("mas.gov.writer", publishes=("seen",))
    (message,) = map_findings([reader], [reader, publisher])
    assert "mas.gov.reader reads map 'seen'" in message
    assert "enable mas.gov.writer" in message
    assert map_findings([reader, publisher], [reader, publisher]) == []
    assert "no installed plugin publishes it" in map_findings([reader], [reader])[0]
    assert map_findings([reader], [reader], reads=False) == []


def test_kernel_maps_are_read_by_anyone_and_published_by_no_plugin() -> None:
    assert map_findings([_card("p", reads=tuple(KERNEL_MAPS))]) == []
    (message,) = map_findings([_card("p", publishes=("usage",))])
    assert "kernel owns" in message


def test_a_map_has_one_publisher() -> None:
    (message,) = map_findings([_card("a", publishes=("m",)), _card("b", publishes=("m",))])
    assert message == "map 'm' has two publishers: a and b"
    assert map_findings([_card("a", publishes=("m",)), _card("a", publishes=("m",))]) == []


def test_usage_is_read_back_from_accounting_and_never_counted_twice() -> None:
    config = KernelConfig(agent_id="a")
    accounting = config.state.owned(ACCOUNTING_MAP)
    assert isinstance(accounting, Accounting)
    accounting.record("LLM_CALL", agent="a")
    accounting.record("LLM_CALL", agent="a")
    accounting.record("TOOL_CALL", agent="a")
    accounting.record_usage({"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}, None, agent="a")
    view = config.state.view(USAGE_MAP)
    row = view.agents["a"]
    assert (row.llm_calls, row.tool_calls, row.input_tokens, row.output_tokens) == (2, 1, 7, 3)
    accounting.record("TOOL_CALL", agent="a")  # the same view, held across a write, is current
    assert view.agents["a"].tool_calls == 2
    with pytest.raises(AttributeError):
        view.agents["a"].tool_calls = 0  # type: ignore[misc]


def test_usage_and_roster_are_checkpointed() -> None:
    config = KernelConfig(agent_id="a")
    config.state.owned(ACCOUNTING_MAP).record_usage({"prompt_tokens": 5, "total_tokens": 5}, None, agent="a")  # type: ignore[attr-defined]
    fill_roster(config.state, {"a": ("lead", "m1"), "b": ("", "m2")})
    payload = json.loads(json.dumps(config.state.snapshot()))
    assert payload[USAGE_MAP]["agents"]["a"]["input_tokens"] == 5
    fresh = KernelConfig(agent_id="a")
    fresh.state.restore(payload, in_process=False)
    assert fresh.state.view(USAGE_MAP).agents["a"].input_tokens == 5
    roster = fresh.state.view(ROSTER_MAP).agents
    assert (roster["a"].role, roster["a"].model, roster["b"].model) == ("lead", "m1", "m2")


def test_a_kernel_map_does_not_change_the_snapshot_id_of_an_idle_run() -> None:
    _, digest = KernelConfig().state.snapshot_and_digest()
    assert digest == {}
