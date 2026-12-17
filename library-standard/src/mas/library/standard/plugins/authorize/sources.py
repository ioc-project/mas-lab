#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Built-in ``team_source`` plugin: ``inline``, teams written in the params (small teams, tests)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar, Self

from mas.library.standard.lib.authorize import TeamSource


class InlineTeams(TeamSource):
    """``teams: {name: [member ids]}``. A bigger team belongs in a directory plugin, not in a manifest."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "required": ["teams"],
        "additionalProperties": False,
        "properties": {
            "teams": {
                "type": "object",
                "additionalProperties": {"type": "array", "items": {"type": "string", "minLength": 1}},
            }
        },
        "examples": [{"teams": {"kit-team": ["kit-member"]}}, {"teams": {}}],
    }

    def __init__(self, teams: Mapping[str, list[str]]) -> None:
        self._teams = {name: list(members) for name, members in teams.items()}

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> Self:
        return cls(params["teams"])

    def members(self, team: str) -> list[str]:
        return list(self._teams.get(team, ()))
