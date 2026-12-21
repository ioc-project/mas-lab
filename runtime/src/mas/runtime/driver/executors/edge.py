#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""E-HUMAN and E-REPLY: what crosses the edge of the agent, to a person and to the caller.

The responder of E-HUMAN is called inline and answers the request it was given; its answer is fed back as a message,
and a question nobody has answered is held by the kernel, never by the executor. E-REPLY records what leaves (the
answer, an error) on the trace of the feed and gives no answer, so nothing it does feeds the kernel.
"""

from __future__ import annotations

from typing import Any

from mas.runtime.driver.executors import obs
from mas.runtime.driver.loop import Executor
from mas.runtime.driver.world import DriverTrace, World
from mas.runtime.schema.egress import EmitClientResponse
from mas.runtime.schema.ingress import HitlResolve


class Human(Executor):
    name = "E-HUMAN"
    serves = ("EmitHitlRequest",)
    answers = (HitlResolve,)

    async def run(self, world: World, trace: DriverTrace, commands: list[Any]) -> list[Any]:
        trace.hitl_requests.extend(commands)
        return [] if world.hitl is None else [world.hitl.resolve(command) for command in commands]


class Reply(Executor):
    name = "E-REPLY"
    serves = ("EmitClientResponse", "RaiseBoundaryError")

    async def run(self, world: World, trace: DriverTrace, commands: list[Any]) -> list[Any]:
        for command in commands:
            if isinstance(command, EmitClientResponse):
                obs.user_out(world, trace, command)
                trace.client_responses.append(command)
            else:
                obs.gov_block_of(world, trace, command)
                trace.boundary_errors.append(command)
        return []
