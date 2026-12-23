<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- A new conversation of an agent (the instance a peer's message opens) gets the run's dataset fixtures (`ctx.tool_fixtures`) and overlay params (`ctx.runtime_params`), as the agent's first instance does. Before, a fixture-backed tool failed in a turn started by a peer's `send` (for example `get_agent_briefing` in hidden-profile: "no briefing fixture").
