#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``deny-pattern``: refuse what leaves when it matches a pattern, unless the recipient is authorized to receive it."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, ClassVar, Self

from mas.library.standard.plugins.release.policy import Candidate, Decision, ReleaseError, ReleasePolicy

_NAMES = {"type": "array", "items": {"type": "string", "minLength": 1}}


class DenyPattern(ReleasePolicy):
    """``deny``: regular expressions searched in the text that leaves. ``ignore_case``: match without regard to case.

    A match denies with the code ``matched`` unless the recipient is authorized (``candidate.authorized``: the
    ``authorize`` policy of the layer allows it, so a list, a team or the keys issued at run time all work and none is
    written here); no match allows. The text, the pattern that matched and the recipient never appear in the decision.
    """

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["deny"],
        "properties": {"deny": _NAMES, "ignore_case": {"type": "boolean"}},
    }

    def __init__(self, patterns: list[re.Pattern[str]]) -> None:
        self._patterns = patterns

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> Self:
        flags = re.IGNORECASE if params.get("ignore_case") else 0
        patterns: list[re.Pattern[str]] = []
        for index, source in enumerate(params["deny"]):
            try:
                patterns.append(re.compile(source, flags))
            except re.error:
                raise ReleaseError(f"deny-pattern: deny[{index}] is not a regular expression") from None
        return cls(patterns)

    async def decide(self, candidate: Candidate) -> Decision:
        if candidate.authorized:
            return Decision(True, "authorized")
        text = candidate.payload.decode("utf-8", errors="replace")
        if any(pattern.search(text) for pattern in self._patterns):
            return Decision(False, "matched")
        return Decision(True, "allowed")
