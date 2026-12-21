from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from mas.runtime.contracts.agent_comm import AgentCommContract
from mas.runtime.contracts.provider_directory import Listing
from mas.runtime.contracts.route_table import RouteConflict, RouteIndex, RouteTableContract, Unclaimed

LOCAL = "local"


@dataclass(frozen=True)
class AgentCommRoute:
    """One link that reaches an agent.

    ``link`` names the link among the routes of the agent (default ``<kind>:<agent id>``); ``priority`` ranks it against
    the other links of the same agent (default: the claim's, explicit 100, local 0). A peer with a second link at a
    different priority has the first as its route and the others as ``alternates``, in the order the table gave them: a
    ``fallback`` step moves a send on to them. ``index`` is the route table that ordered them."""

    agent_id: str
    kind: str
    handler: AgentCommContract
    priority: int | None = None
    link: str = ""
    alternates: tuple[AgentCommRoute, ...] = field(default=(), compare=False)
    index: RouteIndex | None = field(default=None, compare=False, repr=False)
    #: Params of the ``fallback`` step for a send through this route (``max_routes``, ``on``, ``deadline_s``); the
    #: manifest's pipeline gives them. Read only when the route has alternates.
    fallback: Mapping[str, Any] | None = field(default=None, compare=False)

    @property
    def provider(self) -> str:
        """The id of the link within its agent: what the route table and a fallback's ``skip`` call it."""
        return self.link or (LOCAL if self.kind == LOCAL else f"{self.kind}:{self.agent_id}")

    def chain(self) -> tuple[AgentCommRoute, ...]:
        """This route and its alternates, best first."""
        return (self, *self.alternates)


class UnknownDelegationPeerError(ValueError):
    """A delegates_to target has no local or configured remote route."""


class AgentRouteConflict(RouteConflict, UnknownDelegationPeerError):
    """Two links reach one agent at the same priority (what ``has two routes`` always meant)."""


class UnclaimedDelegationPeer(Unclaimed, UnknownDelegationPeerError):
    """``delegates_to`` names agents no link reaches."""


def default_route_table() -> RouteTableContract:
    """The route table plugin the defaults name (``defaults.route_table``)."""
    from mas.runtime.registry import get_registry

    return get_registry().create("route_table", binding=None)


def _peer_chain(agent_id: str, held: AgentCommRoute | Sequence[AgentCommRoute]) -> tuple[AgentCommRoute, ...]:
    """The links one agent id gets from the manifest, with distinct ids (a repeated one gets ``#2``, ``#3``)."""
    links = (held,) if isinstance(held, AgentCommRoute) else tuple(held)
    seen: dict[str, int] = {}
    out: list[AgentCommRoute] = []
    for link in links:
        provider = link.provider
        seen[provider] = seen.get(provider, 0) + 1
        if seen[provider] > 1:
            link = AgentCommRoute(link.agent_id, link.kind, link.handler, link.priority, f"{provider}#{seen[provider]}")
        out.append(link)
    return tuple(out)


#: What a startup scan of peer links found: per provider, its link and the agent ids it serves.
Discovered = Mapping[str, tuple[AgentCommRoute, Sequence[str]]]


def agent_listings(
    local_agent_ids: Collection[str],
    peer_routes: Mapping[str, AgentCommRoute | Sequence[AgentCommRoute]],
    discovered: Discovered | None = None,
) -> tuple[list[Listing], dict[tuple[str, str], AgentCommRoute]]:
    """The listings of the agent links (local ids claim local, each peer link claims its id explicitly), and the link
    behind each ``(agent id, provider)``."""
    listings = [Listing(LOCAL, "agent", tuple(local_agent_ids), claim="local", protocol=LOCAL)]
    links: dict[tuple[str, str], AgentCommRoute] = {}
    for agent_id, held in peer_routes.items():
        for link in _peer_chain(agent_id, held):
            provider = f"{agent_id}/{link.provider}"
            listings.append(
                Listing(provider, "agent", (agent_id,), claim="explicit", protocol=link.kind, priority=link.priority)
            )
            links[(agent_id, provider)] = link
    for provider, (link, names) in (discovered or {}).items():
        listings.append(
            Listing(provider, "agent", tuple(names), claim="discovered", protocol=link.kind, priority=link.priority)
        )
        for name in names:
            links[(name, provider)] = replace(link, agent_id=name, link=provider)
    return listings, links


def build_agent_comm_index(
    local_agent_ids: Collection[str],
    peer_routes: Mapping[str, AgentCommRoute | Sequence[AgentCommRoute]],
    *,
    delegated_names: Collection[str] = (),
    table: RouteTableContract | None = None,
    discovered: Discovered | None = None,
) -> RouteIndex:
    """The route index of the agent ids: what ``ctl validate`` builds to report a tie before anything runs.

    Raises :class:`AgentRouteConflict` for two links at one priority and :class:`UnclaimedDelegationPeer` for a
    ``delegates_to`` name no link reaches; both keep the words the registry always used."""
    listings, _links = agent_listings(local_agent_ids, peer_routes, discovered)
    try:
        return (table or default_route_table()).build(listings, required=[("agent", n) for n in delegated_names])
    except RouteConflict as exc:
        raise AgentRouteConflict(exc.kind, exc.name, exc.first, exc.second, exc.claim, str(exc)) from exc
    except Unclaimed as exc:
        raise UnclaimedDelegationPeer(exc.kind, exc.names, str(exc)) from exc


def build_agent_comm_routes(
    local_agent_ids: Collection[str],
    local_handler: AgentCommContract,
    peer_routes: Mapping[str, AgentCommRoute | Sequence[AgentCommRoute]],
    *,
    delegated_names: Collection[str],
    table: RouteTableContract | None = None,
    discovered: Discovered | None = None,
    fallback: Mapping[str, Any] | None = None,
) -> dict[str, AgentCommRoute]:
    """The best link to each agent id. A peer link replaces the local one (the local link is not a fallback of it); a
    peer with several links at different priorities keeps the others as ``alternates`` of its route, and a tie is
    refused. ``fallback`` (params of the manifest's ``fallback`` step) goes on the routes that have alternates."""
    index = build_agent_comm_index(
        local_agent_ids, peer_routes, delegated_names=delegated_names, table=table, discovered=discovered
    )
    _listings, links = agent_listings(local_agent_ids, peer_routes, discovered)
    local = {a: AgentCommRoute(a, LOCAL, local_handler) for a in local_agent_ids}
    routes: dict[str, AgentCommRoute] = {}
    for name in index.names("agent"):
        found = index.resolve("agent", name)
        wanted = [r for r in found if r.claim != "local"] or list(found)  # an explicit link replaces the local one
        chain = [local[name] if r.provider == LOCAL else links[(name, r.provider)] for r in wanted]
        if len(chain) == 1:
            routes[name] = chain[0]
            continue
        ids = [r.provider for r in wanted]
        named = [
            replace(link, link=provider, alternates=(), index=None) for link, provider in zip(chain, ids, strict=True)
        ]
        own = (table or default_route_table()).build(
            Listing(r.provider, "agent", (name,), claim=r.claim, protocol=r.protocol, priority=r.priority)
            for r in wanted
        )  # the index of this agent's links alone: the one a fallback walks
        routes[name] = replace(named[0], alternates=tuple(named[1:]), index=own, fallback=fallback)
    return routes
