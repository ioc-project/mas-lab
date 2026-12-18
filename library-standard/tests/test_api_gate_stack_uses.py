#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a link, a layer and a stack declare they use, read through ``uses()`` and the legacy default."""

from __future__ import annotations

from mas.library.standard.lib.comm.delegation_api import class_link_uses, link_uses
from mas.library.standard.plugins.agentcomm.local import LocalAgentComm
from mas.library.standard.plugins.agentcomm.stack import StackAgentComm
from mas.library.standard.plugins.agentcomm.trace_context import TraceContextLayer
from mas.testkit.mocks.agent_comm import make_mock_mesh


def _link():  # noqa: ANN202
    return make_mock_mesh()[0]


def test_a_stack_declares_what_its_bottom_link_declares() -> None:
    link = _link()
    stack = StackAgentComm(layers=[link, TraceContextLayer()])
    assert stack.uses() == link_uses(link)


def test_a_layer_declares_what_the_link_below_it_declares() -> None:
    link, layer = _link(), TraceContextLayer()
    StackAgentComm(layers=[link, layer])
    assert link_uses(link) <= layer.uses()


def test_a_stack_reads_whether_its_bottom_carries_the_message_in_process() -> None:
    link = _link()
    stack = StackAgentComm(layers=[link, TraceContextLayer()])
    assert stack.IN_PROCESS is (getattr(link, "IN_PROCESS", False) is True)


def test_a_link_that_declares_nothing_keeps_the_delegation_apis_its_contract_allowed() -> None:
    class Plain:
        pass

    assert class_link_uses(Plain)
    assert class_link_uses(Plain) == link_uses(Plain())


def test_a_local_link_declares_the_delegation_apis_it_carries() -> None:
    assert "delegation.send" in class_link_uses(LocalAgentComm)
