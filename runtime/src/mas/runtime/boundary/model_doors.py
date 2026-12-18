#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The host's model door for a plugin that asks for a summary: ``model.call``.

A summarizer used to hold the whole engine. It now holds an :class:`~mas.runtime.boundary.apis.Api` the host built
from what the class declared (``USES``), and the only function behind ``model.call`` is the engine's summary call: the
plugin cannot reach the engine's other methods, its client or its credentials. A class that did not declare
``model.call`` gets the refuser, and no model call is made."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

from mas.runtime.boundary.apis import Api, build_api, declared_uses

KIND = "summarizer"


def _accepts_model(fn: Callable[..., Any]) -> bool:
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.kind is inspect.Parameter.VAR_KEYWORD or p.name == "model" for p in params)


def engine_summary_call(engine: Any) -> Callable[..., Any] | None:
    """The engine's summary call (async first), as one function ``(prompt, model=None)``; ``None`` when it has none."""
    fn = getattr(engine, "asummarize_messages", None) or getattr(engine, "summarize_messages", None)
    if not callable(fn):
        return None
    takes_model = _accepts_model(fn)

    def call(prompt: list[dict[str, Any]], *, model: str | None = None) -> Any:
        if model and takes_model:
            return fn(prompt, model=model)
        return fn(prompt)

    return call


def engine_model_name(engine: Any) -> str | None:
    """The model the engine runs, as text: a read of a name, not a call."""
    name = getattr(engine, "model", None)
    return str(name).strip() or None if name else None


def summarizer_api(
    plugin_class: type,
    engine: Any | None,
    *,
    context: dict[str, Any] | None = None,
    emit: Callable[[dict[str, Any]], None] | None = None,
    debug_on: bool | None = None,
) -> Api | None:
    """The API of one summarizer: ``model.call`` is the engine's summary call when the class declared it, and a
    refuser when it did not. ``None`` when there is no engine, or it has no summary call: nothing to give."""
    call = engine_summary_call(engine) if engine is not None else None
    if call is None:
        return None
    return build_api(
        KIND,
        plugin_class.__name__,
        declared_uses(plugin_class, KIND),
        {"model.call": call},
        context=context,
        emit=emit,
        debug_on=debug_on,
    )
