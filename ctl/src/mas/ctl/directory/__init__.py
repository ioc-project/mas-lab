#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The contract of an agent directory: a registry where agent records are listed and found.

A directory is a plugin of type ``agent_directory``. It searches, publishes and withdraws records (an OASF record is a
plain mapping). ``search`` is what a MAS needs at run time, to find the agents a directory lists; ``publish`` and
``withdraw`` are how a record gets there. It is built with its ``params`` and a ``reveal`` for its secret refs. It reads
no process environment. An error carries a short fixed text, never the directory's own text.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, ClassVar, Protocol

from mas.runtime.secrets import SecretRef

AGENT_DIRECTORY_TYPE = "agent_directory"

SEARCH, PUBLISH, WITHDRAW = "search", "publish", "withdraw"
CAPABILITIES = frozenset({SEARCH, PUBLISH, WITHDRAW})
#: The fields a ``search`` query may hold. All are optional and they are combined with AND.
QUERY_FIELDS = ("name", "version", "author", "skill", "domain")


class DirectoryError(RuntimeError):
    """A directory call failed. The text names the operation and a short reason, never the directory's own text."""


class Unsupported(DirectoryError):
    """The plugin does not have this capability."""


class AgentDirectory(Protocol):
    """One kind of directory."""

    kind: ClassVar[str]
    PARAMS_SCHEMA: ClassVar[dict[str, Any]]  # an ``x-secret`` property must be a SecretRef
    capabilities: ClassVar[frozenset[str]]  # a subset of CAPABILITIES; the rest are refused with Unsupported

    def __init__(self, params: Mapping[str, Any], reveal: Callable[[SecretRef], str]) -> None:
        """Nothing is contacted, revealed or written here."""

    def search(self, query: Mapping[str, str]) -> list[dict[str, Any]]:
        """The agent records that match ``query``, in the directory's own order.

        ``query`` holds any of ``name``, ``version``, ``author``, ``skill`` (a skill name) and ``domain`` (a domain
        name); each value is a non-empty string and all of them must match. A value with ``*``, ``?`` or ``[...]`` is
        a glob; any other value must match exactly. An empty query matches every record, up to the plugin's limit.
        Each result is the OASF record as a dict, with its ``id`` added and, when the record has them, an ``a2a``
        mapping of the agent's ``url`` and ``card``. ``name``, ``version``, ``authors``, ``skills`` and ``domains``
        are always present.
        """

    def publish(self, record: Mapping[str, Any]) -> str:
        """Store ``record`` and return its id."""

    def withdraw(self, id: str) -> None:  # noqa: A002
        """Remove the record. Withdrawing a record that is already gone is not an error."""


def check_query(query: Mapping[str, str]) -> dict[str, str]:
    """``query`` as a dict, or a DirectoryError when a field is unknown or a value is not a non-empty string."""
    if not isinstance(query, Mapping):
        raise DirectoryError("directory search: the query is not a mapping")
    for field, value in query.items():
        if field not in QUERY_FIELDS:
            raise DirectoryError(f"directory search: {str(field)[:40]!r} is not a query field")
        if not isinstance(value, str) or not value:
            raise DirectoryError(f"directory search: the {field} must be a non-empty string")
    return dict(query)


def directory_class(name: str) -> type | None:
    """The class registered under ``type: agent_directory`` for ``name``, or None."""
    from mas.runtime.registry import get_registry

    registry = get_registry()
    registry.register_type(AGENT_DIRECTORY_TYPE)
    info = registry.resolve_by_type(AGENT_DIRECTORY_TYPE, name)
    return info.load_class() if info is not None else None


def open_directory(plugin: str, params: Mapping[str, Any], reveal: Callable[[SecretRef], str]) -> AgentDirectory:
    """The plugin ``plugin`` built with ``params``. Nothing is contacted yet."""
    cls = directory_class(plugin)
    if cls is None:
        raise DirectoryError(f"directory plugin {plugin!r} is not installed")
    return cls(dict(params), reveal)


def require(directory: AgentDirectory, capability: str) -> None:
    """Refuse an operation the plugin did not declare."""
    if capability not in directory.capabilities:
        raise Unsupported(f"directory {directory.kind!r} does not support {capability}")
