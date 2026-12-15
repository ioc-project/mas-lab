#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E402
from __future__ import annotations

"""fixture_restart / fixture_stop — drop or bounce a fixture mid-run."""

from mas.lab.benchmark.environment.step import ActionResult, EnvironmentContext, EnvironmentStep


class FixtureRestartStep(EnvironmentStep):
    type = "fixture_restart"

    async def act(self, ctx: EnvironmentContext) -> ActionResult:
        name = str(self.config.get("fixture") or self.config.get("name") or "")
        if not name:
            raise ValueError("fixture_restart requires config.fixture")
        ctx.fixtures.restart(name)
        return ActionResult(payload={})


class FixtureStopStep(EnvironmentStep):
    type = "fixture_stop"
    KIT_EXECUTE = {"config": {"fixture": "none"}}
    """A config that lets the conformance kit run execute in a sandbox."""

    async def act(self, ctx: EnvironmentContext) -> ActionResult:
        name = str(self.config.get("fixture") or self.config.get("name") or "")
        if not name:
            raise ValueError("fixture_stop requires config.fixture")
        ctx.fixtures.stop(name)
        return ActionResult(payload={})
