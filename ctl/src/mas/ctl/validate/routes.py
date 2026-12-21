#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Route ties for ``mas-ctl validate``: two explicit claims on one name at one priority.

The route table refuses such a tie when a run starts. This rule builds the same table from what the manifest says, so
the author sees it before anything runs. It covers the three kinds of name the table serves:

- ``llm``: the model names of ``spec.models[]`` (two rows naming one model through different ``kind`` plugins);
- ``tool``: the explicit ``tools`` lists of the infra ``spec.tool_servers[]`` (a star claim is only known at run
  time, so it is not checked here);
- ``agent``: an Application row and the ``links`` it lists (two at one priority), and the MAS agents that name an
  ``endpoint`` row (two rows for one agent id).

The words are the table's: the same message the run would raise.

What a kind of document claims is a *tie checker*: a function ``(spec, ctx) -> list[Listing]`` registered with
:func:`register_tie_checker` for the document kinds it reads. A lane that adds a kind of name to the route table
registers its checker here and the rule reports its ties with the others. The ``llm`` leaves of an infra
(``models.allowed``, ``models.served`` rows and aliases, ``models.mappings``) are checked on an ``InfraBundle`` that
includes several ``LLMProxy`` files.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mas.runtime.contracts.provider_directory import Listing
from mas.runtime.contracts.route_table import RouteConflict


def _table() -> Any:
    from mas.runtime.registry import get_registry

    return get_registry().create("route_table", binding=None)


def _explicit(listings: Iterable[Listing]) -> list[str]:
    try:
        _table().build(list(listings))
    except RouteConflict as exc:
        return [str(exc)]
    return []


def _spec(data: dict[str, Any]) -> dict[str, Any]:
    spec = data.get("spec")
    return spec if isinstance(spec, dict) else {}


def _llm_listings(spec: dict[str, Any]) -> list[Listing]:
    out: list[Listing] = []
    for row in spec.get("models") or []:
        if not isinstance(row, dict):
            continue
        model, kind = str(row.get("model") or "").strip(), str(row.get("kind") or "").strip()
        if model and model != "any" and kind:
            out.append(Listing(kind, "llm", (model,), claim="explicit", protocol=kind))
    return out


def _tool_listings(spec: dict[str, Any]) -> list[Listing]:
    out: list[Listing] = []
    for index, provider in enumerate(spec.get("tool_servers") or []):
        if not isinstance(provider, dict):
            continue
        tools = provider.get("tools", "*")
        names = [tools] if isinstance(tools, str) else tools if isinstance(tools, list) else []
        names = tuple(str(n).strip() for n in names if str(n).strip() and str(n).strip() != "*")
        if names:
            who = str(provider.get("id") or provider.get("name") or f"tool_server#{index}")
            out.append(
                Listing(
                    who,
                    "tool",
                    names,
                    claim="explicit",
                    protocol=str(provider.get("protocol") or provider.get("kind") or ""),
                )
            )
    return out


def _application_listings(spec: dict[str, Any]) -> list[Listing]:
    """An endpoint row and the rows its ``links`` list all reach one agent: their priorities must differ."""
    endpoints = spec.get("endpoints") if isinstance(spec.get("endpoints"), dict) else {}
    out: list[Listing] = []
    for row, binding in endpoints.items():
        if not isinstance(binding, dict) or not binding.get("links"):
            continue
        for step, name in enumerate([row, *map(str, binding["links"])]):
            held = endpoints.get(name) if isinstance(endpoints.get(name), dict) else {}
            priority = (
                held.get("priority") if isinstance(held.get("priority"), int) else (None if step == 0 else 100 - step)
            )
            out.append(
                Listing(
                    name,
                    "agent",
                    (str(row),),
                    claim="explicit",
                    protocol=str(held.get("protocol") or ""),
                    priority=priority,
                )
            )
    return out


def _mas_listings(spec: dict[str, Any]) -> list[Listing]:
    agents = (spec.get("agency") or {}).get("agents") if isinstance(spec.get("agency"), dict) else None
    out: list[Listing] = []
    for entry in agents or []:
        if isinstance(entry, dict) and entry.get("id") and entry.get("endpoint"):
            out.append(Listing(str(entry["endpoint"]), "agent", (str(entry["id"]),), claim="explicit"))
    return out


@dataclass(frozen=True)
class TieContext:
    """What a checker may need beyond the spec: the kind of document and the folder its relative refs start from."""

    kind: str
    base_dir: Path | None = None
    doc_kind: str = ""  # the ``kind:`` the document declares (``InfraBundle``, ``LLMProxy``...)


TieChecker = Callable[[dict[str, Any], TieContext], list[Listing]]

#: document kind (lower case, or ``*`` for every kind) -> the checkers that list what a document of that kind claims.
TIE_CHECKERS: dict[str, list[TieChecker]] = {}


def register_tie_checker(kinds: Iterable[str], checker: TieChecker) -> TieChecker:
    """Make the rule call *checker* on documents of *kinds* (registering a checker twice does nothing)."""
    for kind in kinds:
        held = TIE_CHECKERS.setdefault(kind.lower(), [])
        if checker not in held:
            held.append(checker)
    return checker


def _agent_llm(spec: dict[str, Any], ctx: TieContext) -> list[Listing]:
    source = spec.get("patch") if ctx.kind == "overlay" and isinstance(spec.get("patch"), dict) else spec
    return _llm_listings(source)


def _leaf_names(spec: dict[str, Any]) -> tuple[str, ...]:
    """The names an LLMProxy leaf claims explicitly: ``models.allowed`` (not the star), the model and alias of each
    ``models.served`` row and the keys of ``models.mappings``."""
    models = spec.get("models") if isinstance(spec.get("models"), dict) else {}
    allowed = models.get("allowed")
    names = [allowed] if isinstance(allowed, str) else list(allowed) if isinstance(allowed, list) else []
    for row in models.get("served") or []:
        if isinstance(row, dict):
            names += [row.get("model"), row.get("alias")]
    names += list((models.get("mappings") or {}).keys()) if isinstance(models.get("mappings"), dict) else []
    return tuple(sorted({str(n).strip() for n in names if n and str(n).strip() not in {"", "*"}}))


def _bundle_llm(spec: dict[str, Any], ctx: TieContext) -> list[Listing]:
    """The LLMProxy files an ``InfraBundle`` includes: two of them claiming one model name is a tie."""
    if ctx.base_dir is None or ctx.doc_kind.lower() != "infrabundle":
        return []
    from mas.runtime.spec.source import load_yaml_file

    out: list[Listing] = []
    for ref in spec.get("includes") or []:
        path = ctx.base_dir / str(ref)
        try:
            doc = load_yaml_file(path)
        except Exception:  # an include the refs check reports; this rule has nothing to say about it
            continue
        if not isinstance(doc, dict) or str(doc.get("kind") or "").lower() != "llmproxy":
            continue
        leaf = _spec(doc)
        names = _leaf_names(leaf)
        if names:
            who = str((doc.get("metadata") or {}).get("name") or path.stem)
            out.append(Listing(who, "llm", names, claim="explicit", protocol="llm_proxy"))
    return out


register_tie_checker(["agent", "overlay"], _agent_llm)
register_tie_checker(["*"], lambda spec, ctx: _tool_listings(spec))  # every kind may list tool servers
register_tie_checker(["application"], lambda s, c: _application_listings(s))
register_tie_checker(["mas"], lambda s, c: _mas_listings(s))
register_tie_checker(["infra"], _bundle_llm)


def check_route_conflicts(data: dict[str, Any], kind: str | None, base_dir: Path | None = None) -> list[str]:
    """One message per name (of any kind a checker lists) that two providers claim explicitly at one priority."""
    spec = _spec(data)
    key = str(kind or "").lower()
    ctx = TieContext(key, base_dir, str(data.get("kind") or ""))
    messages: list[str] = []
    for checker in [*TIE_CHECKERS.get("*", []), *TIE_CHECKERS.get(key, [])]:
        listings = checker(spec, ctx)
        for kind_of in dict.fromkeys(item.kind for item in listings):
            names = {n for item in listings if item.kind == kind_of for n in item.names}
            for name in sorted(names):  # one report per name: the table stops at the first tie it meets
                messages += _explicit(i for i in listings if i.kind == kind_of and name in i.names)
    return list(dict.fromkeys(messages))


def check_pipeline_order(data: dict[str, Any]) -> list[str]:
    """One message for each order of the ``spec.pipeline`` steps the run would refuse to build: a ``per: all`` layer
    that must wrap another one (a shared breaker over the ``fallback``) given a priority under it."""
    from mas.runtime.layers.compose import (
        LayerOrderError,
        filter_pipeline_for_kind,
        order_steps,
        require_order,
        split_pipeline_layers,
    )

    steps = _spec(data).get("pipeline")
    if not isinstance(steps, list):
        return []
    messages: list[str] = []
    for kind in ("llm", "tool", "send"):
        shared, _ = split_pipeline_layers(filter_pipeline_for_kind([s for s in steps if isinstance(s, dict)], kind))
        try:
            require_order(order_steps(shared))
        except LayerOrderError as exc:
            messages.append(f"pipeline for {kind}: {exc}")
    return list(dict.fromkeys(messages))
