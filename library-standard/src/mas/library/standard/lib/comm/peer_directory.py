#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Discovery of the agents a link reaches, through the standard provider directory.

A link may claim every agent id it serves (``names: ["*"]``). A scanner asks it which: ``alist_agents()`` of the link
answers the ids (an A2A link answers the name of the agent card it fetches). A link that cannot say raises
:class:`ScanUnsupported` and its claim stays a wildcard. The scan is optional: with no scanner, or with the directory's
``sources`` limited to ``manifest``, the routes are what the manifest lists, as before.

``scan_peers`` declares the links in the directory, runs one scan at startup, and returns the ids each link answered,
which ``build_agent_comm_routes(discovered=...)`` turns into routes of the ``discovered`` claim: below an explicit link
and above the local one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mas.runtime.contracts.provider_directory import Listing, ProviderDirectoryContract, Scanner, ScanUnsupported
from mas.runtime.contracts.route_table import WILDCARD
from mas.runtime.registry.agent_comm_routes import AgentCommRoute


def peer_scanner(link: Any) -> Scanner:
    async def scan() -> list[str]:
        lister = getattr(link, "alist_agents", None)
        if not callable(lister):
            raise ScanUnsupported(type(link).__name__)
        return [str(name) for name in await lister() if str(name).strip()]

    return scan


async def scan_peers(
    directory: ProviderDirectoryContract, links: Mapping[str, AgentCommRoute]
) -> dict[str, tuple[AgentCommRoute, tuple[str, ...]]]:
    """Scan *links* (provider id -> link that claims every agent it serves) once.

    Returns, per provider, its link and the agent ids the scan found (none for a link that could not say). Raises
    ``DiscoveryFailed`` (from the directory) for a link whose scan failed and that never answered before."""
    directory.declare(
        [
            Listing(provider, "agent", (WILDCARD,), claim="discovered", protocol=link.kind)
            for provider, link in links.items()
        ],
        {provider: peer_scanner(link.handler) for provider, link in links.items()},
    )
    await directory.refresh("agent")
    found = {item.provider: tuple(n for n in item.names if n != WILDCARD) for item in directory.listings("agent")}
    return {provider: (link, found.get(provider, ())) for provider, link in links.items()}
