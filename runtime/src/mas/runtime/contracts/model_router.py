#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Contract of a model router: which served model gets this call.

An infra lists the models it serves (``models.served``). A ``model_router`` plugin, named under ``models.router``,
picks one of them for each call, from the request and from what is known of each candidate. Nothing here calls a
model: the choice is a name, and the call goes out as it always did.

A router is a plain synchronous object (the runtime runs it on a worker thread, so a router that scores a prompt
with a library or a service may block), reads no environment variable, and keeps no state between calls that a
second process would need. ``PARAMS_SCHEMA`` is the JSON Schema of ``models.router.params``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar, Self

from mas.runtime.engine.llm_model_catalog import ModelInfo

PLUGIN_TYPE = "model_router"


class RoutingError(ValueError):
    """No candidate fits the call, or the router named a model that is not one."""


@dataclass(frozen=True)
class RouteCandidate:
    """One served model a call may go to."""

    model: str  # the real model name: what an agent writes, and what a router returns
    alias: str = ""  # the name its endpoint is called with, when that is not the model
    hints: tuple[str, ...] = ()  # the labels of its ``models.served`` row
    info: ModelInfo | None = None  # what the model catalog knows of it (window, modalities, price)
    leaf: str = ""  # the LLMProxy leaf that serves it


@dataclass(frozen=True)
class RouteRequest:
    """The call to place: the model the agent asked for, and what the call carries."""

    model: str  # the real model name when it is a served one, else what the engine sent
    messages: Sequence[Mapping[str, Any]] = field(default_factory=tuple)
    tools: bool = False  # the call offers tools
    modalities: frozenset[str] = frozenset({"text"})  # what the messages carry: text, image, audio, ...

    @property
    def prompt(self) -> str:
        """The text of the last user message, for a router that scores a prompt."""
        for message in reversed(self.messages):
            if message.get("role") != "user":
                continue
            content = message.get("content")
            if isinstance(content, str):
                return content
            return " ".join(
                str(part.get("text") or "") for part in content or () if isinstance(part, Mapping) and part.get("text")
            )
        return ""


class ModelRouter(ABC):
    """Picks the served model for one call."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {"type": "object"}

    @classmethod
    @abstractmethod
    def from_spec(cls, params: Mapping[str, Any]) -> Self:
        """Build from ``models.router.params``, already checked against ``PARAMS_SCHEMA``."""

    @abstractmethod
    def route(self, request: RouteRequest, candidates: Sequence[RouteCandidate]) -> str:
        """The ``model`` of the chosen candidate. Raise :class:`RoutingError` when none fits."""
