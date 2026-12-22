#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Contract of a provider directory: what each provider serves, from where, and when it was learned.

A provider (an LLM endpoint, a tool server, an agent link) serves names. The directory holds one :class:`Listing` per
provider and kind: the names, how they were claimed (``explicit`` in the manifest, ``discovered`` by asking the
provider, ``local`` fallback), where they came from and when. A route table is built from them.

``declare`` gives the directory what the manifest says and how to ask each provider (a scanner: an async callable that
answers the provider's names). ``listings`` answers from memory. ``refresh`` asks the scanners, each bounded by a
timeout; a scan that fails never empties a listing that was good (policy ``on_failure: keep_last``, the default), and a
claim of every name that has never been scanned successfully is a hard :class:`DiscoveryFailed` at the first load.
``snapshot`` is the bytes of what the directory knows and ``restore`` takes them back with no call to any provider, so a
replay routes as the run did and a new run can start from the last scan of its workspace.

A directory that declares the ``probe`` capability also takes ``probes`` in ``declare`` (how to health-check each
provider: ``async () -> Probe``) and answers ``async probe(kind=None) -> {provider: ok}``: it marks a provider that is
down ``ok=False`` without scanning, and keeps its names. A host timer calls ``due()``, ``probe()`` and ``refresh()``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol, Self, runtime_checkable

from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass

PLUGIN_TYPE = "provider_directory"

CAPABILITY_NAMES = ("manifest", "scan", "refresh", "persist", "probe")

KINDS = ("llm", "tool", "agent")
CLAIMS = ("explicit", "discovered", "local")
SOURCES = ("manifest", "scan", "snapshot")

#: How a provider is asked for its names: an async callable that answers them, or raises.
Scanner = Callable[[], Awaitable[Sequence[str]]]


class DiscoveryFailed(ClassifiedFailure):
    """A provider could not be asked for its names. The class is the cause's."""

    def __init__(self, provider: str, cause: BaseException | str, *, failure_class: FailureClass | None = None) -> None:
        if failure_class is None:
            failure_class = getattr(cause, "failure_class", FailureClass.TRANSIENT)
        super().__init__(
            f"discovery of {provider!r} failed: {cause}", failure_class=failure_class, code="DISCOVERY_FAILED"
        )
        self.provider = provider


class ScanUnsupported(Exception):  # noqa: N818 - a signal, not a failure
    """A scanner raises it when the provider cannot list its names: the claim stays a wildcard, nothing failed."""


@dataclass(frozen=True)
class Listing:
    """What one provider serves for one kind.

    ``names`` may be ``("*",)``: the provider claims every name (a wildcard) until a scan says which."""

    provider: str
    kind: str  # llm | tool | agent
    names: tuple[str, ...] = ()
    claim: str = "explicit"  # explicit | discovered | local
    protocol: str = ""
    priority: int | None = None  # None: the default of the claim
    target: str = ""  # the health key (llm:..., tool:..., peer:...)
    source: str = "manifest"  # manifest | scan | snapshot
    fetched_at: float = 0.0
    ttl_s: float | None = None
    ok: bool = True  # the last scan of this provider worked
    error: str = ""


@runtime_checkable
class ProviderDirectoryContract(Protocol):
    """What a caller asks of a provider directory."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]]
    CAPABILITIES: ClassVar[Mapping[str, bool]]

    @classmethod
    def from_spec(cls, params: Mapping[str, Any], *, clock: Callable[[], float] | None = None) -> Self:
        """Build from the params, already checked against ``PARAMS_SCHEMA``. *clock* is the wall time source (tests
        inject one; the default is the runtime's)."""

    def declare(self, listings: Sequence[Listing], scanners: Mapping[str, Scanner] | None = None) -> None:
        """Take the manifest's listings and how to ask each provider (by ``provider`` id). No call is made."""

    def listings(self, kind: str | None = None) -> tuple[Listing, ...]:
        """What the directory knows, for *kind* or for all, in declaration order. From memory; calls no provider."""

    def due(self) -> bool:
        """Whether a listing is older than its ``ttl_s`` by the directory's clock."""

    async def refresh(self, kind: str | None = None) -> tuple[Listing, ...]:
        """Ask the scanners (of *kind*, or all), each within the timeout, and keep the answers. Raises
        :class:`DiscoveryFailed` for a wildcard that has never been scanned."""

    def snapshot(self) -> bytes:
        """The bytes of what is known (canonical JSON): the same listings give the same bytes."""

    def restore(self, blob: bytes) -> None:
        """Take a :meth:`snapshot` back. Calls no provider. Raises ``ValueError`` for bytes that are not one."""
