#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Generic tool-name routing across provider plugins.

The runtime is a name → provider map. Plugins register first; ``tools: "*"``
providers are queried at runtime initialization and the registry is updated
with the advertised names. Explicit lists skip that query.

The **local** plugin is the default. With no external providers, an implicit
local overlay owns every ``spec.tools`` name.

As soon as any external provider plugin is present, that implicit local overlay
is off. Every in-process name must be claimed:

- an external plugin (``tools: "*"`` after discovery, or an explicit list)
- or an explicit ``kind: local`` overlay (``tools: "*"`` = remaining names,
  or an explicit list)

Unclaimed names raise :class:`UnclaimedToolError`. Runtime system tools
(``request_human_input``, ``inform_user``, ``spawn_subagent``,
``create_subagent``) stay implicit-local.

Star claims are not checked at ``mas-ctl validate`` — presence is filled at
init. Explicit lists skip that query and can be checked at validate (names
against ``spec.tools``). Local YAML is re-checked at init.

The claims become :class:`~mas.runtime.contracts.provider_directory.Listing` s and the standard ``route_table``
builds one index from them: explicit (100) beats discovered (50) beats local (0); two providers at the same priority
for one name are a conflict. A name keeps its lower routes after the head one, so a ``fallback`` layer can move a
call on to the next; without one, a call goes to the head route.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from mas.runtime.contracts.provider_directory import Listing
from mas.runtime.contracts.route_table import RouteConflict, RouteIndex, Unclaimed

SYSTEM_TOOL_NAMES: frozenset[str] = frozenset(
    {"request_human_input", "inform_user", "spawn_subagent", "create_subagent"}
)


class ToolRouteConflictError(ValueError):
    """Two providers claimed the same tool name with equal specificity."""


class UnclaimedToolError(ValueError):
    """A spec.tools name has no provider owner while an external plugin is present."""


class ExplicitToolUnavailableError(ValueError):
    """An explicit tools: [name, …] claim is missing from the provider at init."""


@dataclass(frozen=True)
class ProviderClaim:
    name: str
    advertised: tuple[str, ...]
    claim: str | tuple[str, ...]
    handler: Any
    origin: str = "external"  # "local" | "external"


@dataclass(frozen=True)
class ToolRoute:
    tool_name: str
    provider_name: str
    via: str  # "explicit" | "discover" | "local"
    handler: Any | None  # owning plugin; None only in routing unit tests


def is_star_claim(claim: str | tuple[str, ...] | None) -> bool:
    """True when the provider claims whatever it currently advertises."""
    return claim is None or claim == "*" or claim == ("*",)


def _explicit_tool_names(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, str):
        token = raw.strip()
        return (token,) if token and token != "*" else ()
    if isinstance(raw, (list, tuple)):
        return tuple(str(item).strip() for item in raw if str(item).strip() and str(item) != "*")
    return ()


def _advertised_tool_names(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, str):
        token = raw.strip()
        return (token,) if token else ()
    if isinstance(raw, (list, tuple)):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    return ()


def tool_server_claim(server_id: str, server: dict[str, Any] | None) -> ProviderClaim:
    """Map one infra tool-server row onto the same claim object providers use."""
    payload = server or {}
    raw = payload.get("tools")
    if raw == "":
        raw = None
    sid = str(server_id)
    advertised = _advertised_tool_names(payload.get("advertised"))
    if is_star_claim(raw):
        return ProviderClaim(name=sid, advertised=advertised, claim="*", handler=sid, origin="external")
    names = _explicit_tool_names(raw)
    return ProviderClaim(name=sid, advertised=names, claim=names, handler=sid, origin="external")


_CLAIM_OF_VIA = {"explicit": "explicit", "discover": "discovered", "local": "local"}
_VIA_OF_CLAIM = {v: k for k, v in _CLAIM_OF_VIA.items()}


def via_of(claim: str) -> str:
    """The ``ToolRoute.via`` word of a route claim."""
    return _VIA_OF_CLAIM.get(claim, claim)


def _new_table() -> Any:
    """The default ``route_table`` plugin of the registry, with its default params."""
    from mas.runtime.registry import get_registry

    registry = get_registry()
    name = str(registry.default_for("route_table") or "")
    variant = registry.resolve_by_type("route_table", name) if name else None
    if variant is None:
        raise RuntimeError(f"no route_table plugin {name!r} is installed; install a library that ships one")
    return variant.load_class().from_spec({})


def _as_listing(p: ProviderClaim, *, star_claim: str) -> Listing | None:
    names = claimed_names(p.claim, p.advertised)
    if not names:
        return None
    claim = star_claim if is_star_claim(p.claim) else "explicit"
    return Listing(provider=p.name, kind="tool", names=names, claim=claim, protocol=p.origin, source="manifest")


def tool_listings(
    local_names: list[str],
    providers: list[ProviderClaim],
    *,
    system_names: frozenset[str] = SYSTEM_TOOL_NAMES,
) -> tuple[list[Listing], dict[str, Any]]:
    """The listings the claims make, and the handler of each provider id.

    With no external provider every local name belongs to the implicit local provider. With one, only what the claims
    list is served, plus the runtime system tools (implicit local)."""
    externals = [p for p in providers if p.origin != "local"]
    local_ps = [p for p in providers if p.origin == "local"]
    local_handler = next((p.handler for p in local_ps if p.handler is not None), None)
    handlers: dict[str, Any] = {p.name: p.handler for p in providers}
    if not externals:
        handlers["local"] = local_handler
        names = tuple(dict.fromkeys(n for n in local_names if n))
        return ([Listing("local", "tool", names, "local", "local")] if names else []), handlers
    listings = [lst for p in externals if (lst := _as_listing(p, star_claim="discovered")) is not None]
    listings += [lst for p in local_ps if (lst := _as_listing(p, star_claim="local")) is not None]
    held = {name for lst in listings for name in lst.names}
    implicit = tuple(dict.fromkeys(n for n in local_names if n and n in system_names and n not in held))
    if implicit:
        handlers.setdefault("local", local_handler)
        listings.append(Listing("local", "tool", implicit, "local", "local"))
    return listings, handlers


def _mapped(exc: Exception) -> Exception:
    if isinstance(exc, RouteConflict):
        return ToolRouteConflictError(str(exc))
    if isinstance(exc, Unclaimed):
        return UnclaimedToolError(str(exc))
    return exc


def build_tool_index(
    local_names: list[str],
    providers: list[ProviderClaim],
    *,
    system_names: frozenset[str] = SYSTEM_TOOL_NAMES,
) -> tuple[RouteIndex, dict[str, Any]]:
    """The route index of the claims (built once; the caller swaps it on a refresh) and the handler of each provider.

    Raises :class:`ToolRouteConflictError` for a name two providers claim at one priority and
    :class:`UnclaimedToolError` for a ``local_names`` entry no provider serves while an external provider exists."""
    listings, handlers = tool_listings(local_names, providers, system_names=system_names)
    externals = any(p.origin != "local" for p in providers)
    required = tuple(("tool", n) for n in dict.fromkeys(local_names) if n) if externals else ()
    try:
        return _new_table().build(listings, required), handlers
    except (RouteConflict, Unclaimed) as exc:
        raise _mapped(exc) from exc


def head_routes(index: RouteIndex, handlers: dict[str, Any], order: Sequence[str] = ()) -> dict[str, ToolRoute]:
    """The best route of each tool name (what a call with no fallback reaches). The names of ``order`` come first, in
    that order (the order the local provider lists its tools, system tools before the application's); the others
    follow, sorted."""
    out: dict[str, ToolRoute] = {}
    served = set(index.names("tool"))
    for name in (*dict.fromkeys(n for n in order if n in served), *sorted(served - set(order))):
        route = index.resolve("tool", name)[0]
        out[name] = ToolRoute(name, route.provider, via_of(route.claim), handlers.get(route.provider))
    return out


def build_tool_routes(
    local_names: list[str],
    providers: list[ProviderClaim],
    *,
    system_names: frozenset[str] = SYSTEM_TOOL_NAMES,
) -> dict[str, ToolRoute]:
    """The head route of each tool name.

    ``ProviderClaim.advertised`` for a ``*`` claim must already be the result of the runtime-init discovery query.
    Explicit claims pass the listed names as advertised; availability is checked separately (validate and/or init).
    """
    index, handlers = build_tool_index(local_names, providers, system_names=system_names)
    return head_routes(index, handlers, local_names)


def claimed_names(claim: str | tuple[str, ...] | None, advertised: tuple[str, ...]) -> tuple[str, ...]:
    advertised_set = {n for n in advertised if n}
    if is_star_claim(claim):
        return tuple(sorted(advertised_set))
    wanted = [str(n) for n in (claim or ()) if n and n != "*"]
    return tuple(n for n in wanted if n in advertised_set)


class ToolOwners:
    """Which provider owns a tool name, from the claims of the tool servers: built once, read per call.

    A star claim that advertises no names yet owns any name but the runtime system tools (a wildcard listing); one that
    advertises names owns only those. Claims in conflict leave no owner at all (the call dispatches raw). A refresh
    builds another instance and the holder swaps the reference; a lookup is a dict read and never rebuilds."""

    def __init__(self, providers: list[ProviderClaim]) -> None:
        listings: list[Listing] = []
        for p in providers:
            star = is_star_claim(p.claim)
            names = claimed_names(p.claim, p.advertised) if not (star and not p.advertised) else ("*",)
            if names:
                listings.append(
                    Listing(p.name, "tool", names, "discovered" if star else "explicit", p.origin, source="manifest")
                )
        try:
            self.index: RouteIndex | None = _new_table().build(listings)
        except RouteConflict:
            self.index = None

    @property
    def version(self) -> str:
        return self.index.version if self.index is not None else ""

    def routes(self, tool: str) -> tuple[Any, ...]:
        """The routes of *tool*, best first; ``()`` when none, in conflict, or a system tool no server lists."""
        token = str(tool or "").strip()
        if not token or self.index is None:
            return ()
        if token in SYSTEM_TOOL_NAMES and token not in self.index.names("tool"):
            return ()
        return self.index.resolve("tool", token)

    def owner(self, tool: str) -> str | None:
        found = self.routes(tool)
        return found[0].provider if found else None


def owner_for_tool(tool: str, providers: list[ProviderClaim]) -> str | None:
    """Provider that owns *tool*, or ``None`` if unclaimed or conflicting. One-shot: it builds a :class:`ToolOwners`,
    so a caller that looks up more than once keeps the :class:`ToolOwners`."""
    return ToolOwners(providers).owner(tool)
