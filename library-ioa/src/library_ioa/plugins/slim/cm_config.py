#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Static Channel Manager: the declared groups as the manager's startup config. No gRPC, no signing.

``StaticChannelManager`` is a :class:`GroupControl` that starts empty. ``reconcile`` fills it from the spec, and
``config()`` is the ``channel-manager:`` YAML document with those channels. The manager creates them on startup, so
they are unowned (no grant is needed) and fixed until the file changes: it is in config mode and refuses
write calls. Names are the SLIM names the manager uses, ``org/ns/<group>`` for a channel and ``org/ns/<app>`` for
a participant (the three-part form a node routes on).
"""

from __future__ import annotations

from typing import Any

import yaml
from mas.library.standard.lib.comm.group_control import GroupControl, reconcile
from mas.runtime.boundary.agentcomm.protocol import AgentCommError

from library_ioa.plugins.slim.cm_client import DEFAULT_API, assert_cm_endpoint_allowed
from library_ioa.plugins.slim.names import participant_name

DEFAULT_NODE = "http://127.0.0.1:46357"


class StaticChannelManager:
    """Declared groups held in memory, rendered as the Channel Manager startup config."""

    def __init__(self, namespace: str, service: str, *, mls: bool = True) -> None:
        if len([p for p in namespace.split("/") if p]) != 2:
            raise AgentCommError(f"namespace {namespace!r} must be org/ns")
        self.namespace = namespace
        self.service = service
        self.mls = bool(mls)
        self._channels: dict[str, set[str]] = {}

    def create_channel(self, name: str, members: list[str], options: dict[str, Any] | None = None) -> str:
        if options:
            raise AgentCommError("create_channel options are not supported by a static Channel Manager")
        if not name or "/" in name:
            raise AgentCommError(f"group {name!r} must be one SLIM name component (no '/')")
        self._channels[name] = set(members)
        return name

    def invite(self, channel: str, member: str) -> None:
        self._channels[channel].add(member)

    def remove(self, channel: str, member: str) -> None:
        self._channels[channel].discard(member)

    def close_channel(self, channel: str) -> None:
        self._channels.pop(channel, None)

    def members(self, channel: str) -> list[str]:
        return sorted(self._channels[channel])

    def channels(self) -> list[str]:
        return sorted(self._channels)

    def config(self, *, node: str = DEFAULT_NODE, api: str = DEFAULT_API) -> dict[str, Any]:
        """The ``channel-manager:`` document. The caller adds ``auth`` (a secret reference) to it."""
        empty = sorted(name for name, members in self._channels.items() if not members)
        if empty:
            raise AgentCommError(f"the Channel Manager refuses a channel with no participants: {empty}")
        return {
            "channel-manager": {
                "slim-connection": {"endpoint": node, "tls": {"insecure": True}},
                "api-server": {"endpoint": api, "tls": {"insecure": True}},
                "local-name": f"{self.namespace}/channel-manager",
                "channels": [
                    {
                        "name": f"{self.namespace}/{name}",
                        "participants": sorted(participant_name(self.service, m) for m in members),
                        "mls-enabled": self.mls,
                    }
                    for name, members in sorted(self._channels.items())
                ],
            }
        }


def channel_manager_config(
    groups: dict[str, list[str]],
    *,
    identity: str,
    secret_file: str,
    mls: bool = True,
    node: str = DEFAULT_NODE,
    api: str = DEFAULT_API,
) -> str:
    """The YAML startup config that declares *groups* (name to agent ids) for agents under *identity* (org/ns/svc).

    The manager authenticates to the node with the shared secret in *secret_file* (a ``${file:...}`` reference the
    manager resolves; the secret is never written here). The API server is plaintext, so it must be on loopback.
    """
    assert_cm_endpoint_allowed(api)
    parts = [p for p in identity.split("/") if p]
    if len(parts) != 3:
        raise AgentCommError(f"identity {identity!r} must be org/ns/service")
    manager: GroupControl = StaticChannelManager("/".join(parts[:2]), identity, mls=mls)
    reconcile(manager, groups)
    document = manager.config(node=node, api=api)  # type: ignore[attr-defined]
    document["channel-manager"]["auth"] = {"type": "shared_secret", "secret": f"${{file:{secret_file}}}"}
    return yaml.safe_dump(document, sort_keys=False)
