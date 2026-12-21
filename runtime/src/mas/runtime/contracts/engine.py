#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Contract of an engine: what runs the model, tool and memory calls the kernel asks for (M_model / M_tool).

An engine answers one ``InvokeEngineIo`` with one ``EngineIoReturn``; a failure is an ERROR return, never an
exception (a cancelled call is the one that propagates). ``capabilities`` says what else it does, and the host asks
for that and nothing more, so no host code names an engine class:

- ``llm``: ``describe()`` says which model is called with what sampling, and ``aexchange_snapshot`` shows the
  request about to go out;
- ``tools``: it runs the tools of a ``tool_provider`` and the ``engine_tool_provider`` contracts, and exposes
  ``tool_provider``, ``engine_tool_contracts``, ``delegation``, ``manifest`` and ``manifest_dir`` for the host to bind;
- ``summarize``: ``asummarize_messages`` is a one-off completion for the llm summarizer;
- ``stream``: it can stream a completion; ``interrupt``: a model call of it can be cancelled by a steer;
- ``budget``: it refuses a call over ``spec.budget`` on the registry of ``kernel_config`` (the host sets it). An
  engine that does not declare it is refused a spec that sets a budget.

A capability that is not declared is not used, never guessed. ``PARAMS_SCHEMA`` (when the engine is a plugin) is the
JSON Schema of its params."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from mas.runtime.aio import run_sync, warn_sync_plugin
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn

PLUGIN_TYPE = "engine"


CAPABILITIES = frozenset({"llm", "tools", "summarize", "stream", "budget", "interrupt"})


@dataclass(frozen=True)
class CallDescription:
    """What an ``llm`` engine will send for a model call: pure, the same for the same engine state."""

    model: str = ""
    manifest: dict[str, Any] | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    reasoning_effort: str | None = None


class NoEngine(LookupError):
    """No ``engine`` plugin of that name is installed."""


def new_engine(name: str | None = None, /, **params: Any) -> Any:
    """An engine of the ``engine`` plugin ``name`` (none: the registry default, ``live``), built with ``params``.

    The host names a plugin, never a class: ``live`` runs model and tool calls, ``simulated`` answers from a script."""
    from mas.runtime.registry import get_registry

    registry = get_registry()
    wanted = name or registry.default_for(PLUGIN_TYPE)
    variant = registry.resolve_by_type(PLUGIN_TYPE, wanted) if wanted else None
    if variant is None:
        raise NoEngine(f"no {PLUGIN_TYPE} plugin {wanted!r} is installed; install a library that ships one")
    return variant.load_class()(**params)


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def describe_call(
    *,
    model: Any = "",
    manifest: Any = None,
    max_tokens: Any = None,
    temperature: Any = None,
    reasoning_effort: Any = None,
) -> CallDescription:
    """A :class:`CallDescription` of whatever an engine holds: a field of the wrong kind is left unset, not guessed."""
    return CallDescription(
        model=model.strip() if isinstance(model, str) else "",
        manifest=manifest if isinstance(manifest, dict) else None,
        max_tokens=max_tokens if _whole(max_tokens) else None,
        temperature=temperature
        if isinstance(temperature, (int, float)) and not isinstance(temperature, bool)
        else None,
        reasoning_effort=reasoning_effort if isinstance(reasoning_effort, str) and reasoning_effort else None,
    )


@runtime_checkable
class EngineContract(Protocol):
    """Invoke engine I/O requested by kernel egress. The runtime awaits ``ainvoke``."""

    capabilities: frozenset[str]

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn: ...


def capabilities_of(engine: Any) -> frozenset[str]:
    """What *engine* declares; an object that declares nothing (a bare test double) declares nothing."""
    if engine is None:
        return frozenset()
    try:
        declared = object.__getattribute__(engine, "capabilities")  # not __getattr__: a MagicMock invents attributes
    except AttributeError:
        return frozenset()
    return declared if isinstance(declared, frozenset) else frozenset()


async def ainvoke_call(engine: Any, io: InvokeEngineIo) -> EngineIoReturn:
    """Await ``engine.ainvoke``. An engine that only has a blocking ``invoke`` runs it in a worker thread."""
    ainvoke = getattr(engine, "ainvoke", None)
    if callable(ainvoke):
        return await ainvoke(io)
    warn_sync_plugin(engine, "invoke", "ainvoke")
    return await run_sync(engine.invoke, io)


async def apreview_call(engine: Any, op: str, *, correlation_id: int = 0) -> str:
    """The preview text of one call: ``aexchange_preview`` when the engine has it, else its sync twin."""
    apreview = getattr(engine, "aexchange_preview", None)
    if callable(apreview):
        return str(await apreview(op, correlation_id=correlation_id) or "")
    preview = getattr(engine, "exchange_preview", None)
    return str(preview(op, correlation_id=correlation_id) or "") if callable(preview) else ""
