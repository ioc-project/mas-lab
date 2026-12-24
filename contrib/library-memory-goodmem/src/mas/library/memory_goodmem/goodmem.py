#  Copyright (c) 2026 PAIR Systems, Inc.
#  SPDX-License-Identifier: Apache-2.0
"""GoodMem semantic memory for MAS-Lab agents.

A Flavour binds a memory to a GoodMem space:

    bind:
      memory:
        facts: {url: "goodmem://localhost:8080", space_id: "<space uuid>", secret: {secret: goodmem}}

`goodmem://` is plain HTTP (for a local service), `goodmems://` is HTTPS. GoodMem stores memories and chunks under
UUIDs. The provider preserves the seed key (here, `f004`) so a tool trace can identify the fact.

Example:
    provider = GoodMemMemoryProvider(url=URL, space_id=SPACE, api_key={"secret": "goodmem"})
    provider.write_memory("semantic", {"key": "f004", "content": "Daily budget: $200"})
    matches = provider.read_memory("semantic", {"search": "daily budget", "limit": 3})
"""

from __future__ import annotations

import json
import ssl
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from itertools import groupby
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import UUID, uuid5

import httpx
from mas.library.standard.plugins.memory.memory_provider_plugin import MemoryProviderPlugin
from mas.runtime.contracts.content_types import text_of
from mas.runtime.contracts.memory_contract import MemoryBinding
from mas.runtime.secrets.ref import parse_secret_ref
from mas.runtime.secrets.transport import httpx_client_kwargs_for, reveal_headers_for

if TYPE_CHECKING:
    from goodmem import Goodmem
    from goodmem.models.memory import Memory


def _ordered_json(encoded: str | bytes) -> str:
    """Sort object fields recursively by their JSON field names."""
    return json.dumps(json.loads(encoded), sort_keys=True)


def _matches_seed_content(stored: bytes | None, text: str, *, is_object: bool) -> bool:
    """Compare text exactly and allow older JSON objects to have a different field order."""
    if stored == text.encode():
        return True
    if stored is None or not is_object:
        return False
    # Older writers serialized objects in insertion order. A prior seed with
    # the same key could also contain arbitrary text that cannot be parsed.
    try:
        return _ordered_json(stored) == text
    except ValueError:
        return False


#: The address schemes of a row and the transport each one means. ``http`` and ``https`` are for a row that names the
#: plugin (``plugin: goodmem``); ``goodmem`` and ``goodmems`` are the short forms its library row declares.
_SCHEMES = {"goodmem": "http", "goodmems": "https", "http": "http", "https": "https"}

#: The most chunks one search asks the service for when other agents' chunks have to be skipped.
_MAX_CHUNKS = 1000

#: The metadata field that holds the memory's metadata as JSON text. GoodMem keeps every number as a double (1 comes
#: back as 1.0, and so would a version), so the exact values are kept here and read back from here. The same values
#: are also stored as plain metadata fields, for what GoodMem itself can show or filter on.
_TYPED = "mas_metadata"


def _decoded(stored: dict[str, Any] | None) -> dict[str, Any]:
    """A memory's metadata with the types it was written with (a memory written without ``_TYPED`` is read as is)."""
    stored = dict(stored or {})
    text = stored.pop(_TYPED, None)
    if isinstance(text, str):
        try:
            exact = json.loads(text)
        except ValueError:
            return stored
        if isinstance(exact, dict):
            return exact
    return stored


def _encoded(metadata: dict[str, Any]) -> dict[str, Any]:
    """What GoodMem is given for ``metadata``: the fields themselves and, beside them, the same fields as JSON text."""
    return {**metadata, _TYPED: json.dumps(metadata, sort_keys=True)}


def _tie_ordered(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The service's order, with items of equal score put in the order of their keys.

    The service breaks a tie by memory id, which differs from one space to another, so the same memories would be
    returned in another order each time they are written again. The same content gives the same answer in the same
    order, so the same prompt and the same cache key."""
    ordered: list[dict[str, Any]] = []
    for _, tied in groupby(items, key=lambda item: item["metadata"]["relevance_score"]):
        ordered.extend(sorted(tied, key=lambda item: (item["key"], item["content"])))
    return ordered


def _query_text(search: Any) -> str:
    """The text of a search without the control characters GoodMem refuses; empty when nothing searchable is left."""
    return "".join(ch for ch in str(search) if ch >= " " or ch in "\t\n").strip()


class GoodMemMemoryProvider(MemoryProviderPlugin):
    """A synchronous semantic memory provider bound to one existing space.

    Request failures such as an HTTP 403 propagate as GoodMem SDK exceptions.
    GoodMem can also report a failure for an individual memory inside a
    successful batch or retrieval response. See the methods below for those errors.

    Attributes:
        url: Base URL of the GoodMem service.
        space_id: UUID used to scope reads, writes, and named seed IDs.
        api_key: Parsed MAS-Lab secret reference, resolved when opening a client.
    """

    @classmethod
    def from_binding(cls, binding: MemoryBinding) -> GoodMemMemoryProvider:
        """Build the provider from a ``bind.memory`` row.

        The address says how to reach the service: ``http://host:port`` or ``https://host:port`` (with ``plugin:
        goodmem`` in the row), or the short forms ``goodmem://`` (HTTP) and ``goodmems://`` (HTTPS).
        The row's ``space_id`` names the existing space and its ``secret`` the API key.

        Raises:
            ValueError: The row has no host, space_id or secret, or sets a field this backend does not read.
        """
        parts = urlsplit(binding.url)
        try:
            port = parts.port  # a bad port is refused here, not at the first request
        except ValueError:
            port = -1
        if (
            parts.scheme.lower() not in _SCHEMES
            or not parts.hostname
            or port == -1
            or parts.username is not None
            or parts.password is not None
            or parts.path not in ("", "/")
            or parts.query
            or parts.fragment
        ):
            raise ValueError(
                f"memory {binding.name!r}: write the address as http(s)://HOST[:PORT] (or goodmem://HOST[:PORT], "
                "goodmems://HOST[:PORT]), with no user, path, query or fragment (the key goes in `secret`)"
            )
        params = dict(binding.params)
        space_id = params.pop("space_id", None)
        if not space_id:
            raise ValueError(f"memory {binding.name!r}: the row needs space_id, the UUID of an existing GoodMem space")
        ca_file = params.pop("ca_file", None)
        if params:
            raise ValueError(f"memory {binding.name!r}: unknown GoodMem field(s) {sorted(params)}")
        if ca_file is not None and (
            not isinstance(ca_file, str) or not ca_file or _SCHEMES[parts.scheme.lower()] != "https"
        ):
            raise ValueError(
                f"memory {binding.name!r}: ca_file is the path of a certificate file, "
                "and only an HTTPS address (https:// or goodmems://) uses it"
            )
        if binding.secret is None:
            raise ValueError(f"memory {binding.name!r}: the row needs a secret holding the GoodMem API key")
        return cls(
            url=f"{_SCHEMES[parts.scheme.lower()]}://{parts.netloc}",
            space_id=str(space_id),
            api_key=binding.secret,
            agent_id=binding.agent_id,
            name=binding.name,
            ca_file=ca_file,
        )

    def __init__(
        self, *, url: str, space_id: str, api_key: Any, agent_id: str = "", name: str = "", ca_file: str | None = None
    ) -> None:
        """Configure access to an existing GoodMem space.

        Args:
            url: GoodMem service URL. Use HTTPS for remote services.
            space_id: UUID string of the space whose embedder will index the data.
            api_key: A secret reference such as `{"secret": "goodmem"}`, or a parsed `SecretRef`.
            agent_id: The agent that owns this memory. With `name`, it scopes the memory ids and what a read returns,
                so agents and memories that share a space do not overwrite or read each other.
            name: The name the agent gave the memory.
            ca_file: Path of a PEM file with the certificate (or its authority) of an HTTPS service that signs with
                its own certificate, such as a default local install. The server is verified against it; the check is
                never switched off. Unset: the system's trusted authorities.

        Raises:
            ValueError: The space ID is invalid.
            SecretRefError: The credential is an invalid secret reference.
        """
        self.url = url
        self.space_id = UUID(space_id)
        self.api_key = parse_secret_ref(api_key, field="GoodMem api_key")
        self.agent_id = agent_id
        self.name = name
        self.ca_file = ca_file
        self._scope = {k: v for k, v in (("mas_agent", agent_id), ("mas_memory", name)) if v}

    @contextmanager
    def _client(self) -> Iterator[Goodmem]:
        """Open an operation-scoped SDK client using MAS-Lab's secret transport."""
        # SQLite-only installations can load the plugin registry without the GoodMem SDK.
        try:
            from goodmem import Goodmem
        except ImportError as exc:
            raise ImportError("The GoodMem SDK is missing: reinstall mas-lab-library-memory-goodmem.") from exc

        headers = reveal_headers_for(self.url, {"x-api-key": self.api_key}, what="GoodMem credential")
        tls = {"verify": ssl.create_default_context(cafile=self.ca_file)} if self.ca_file else {}
        with httpx.Client(
            base_url=self.url, headers=headers, timeout=30, **tls, **httpx_client_kwargs_for(self.url)
        ) as http:
            yield Goodmem(http_client=http)

    def _memory_id(self, key: str | None) -> str | None:
        """Derive a repeatable UUID within this space, or let GoodMem assign one."""
        return str(uuid5(self.space_id, json.dumps([self.agent_id, self.name, key]))) if key else None

    def _existing_seeds(self, client: Goodmem, group: list[dict[str, Any]]) -> dict[str, Memory]:
        """Fetch named seeds in bulk so a replay can verify their original content."""
        ids = [mid for payload in group if (mid := self._memory_id(payload.get("key")))]
        # For a single seed, create first and pay for a GET only on conflict.
        if len(ids) < 2:
            return {}
        batch = client.memories.batch_get(memory_ids=ids, include_content=True)
        existing = {}
        # Only gRPC NOT_FOUND (5) means the seed is missing. Treating a denied
        # read as a miss would trigger an unintended write.
        for item in batch.results:
            if item.success and item.memory is not None:
                existing[item.memory.memory_id] = item.memory
            elif item.error is None or item.error.code != 5:
                raise RuntimeError(f"GoodMem could not read seed {item.memory_id}")
        return existing

    def _store(
        self, client: Goodmem, payload: dict[str, Any], existing: dict[str, Memory], *, replace: bool = False
    ) -> Memory:
        """Create a memory, or verify that an earlier write stored the same seed.

        With ``replace`` (a rewrite by the agent, not a seed replay) a named memory whose content or metadata differ is
        deleted and written again, and its ``mas_version`` moves on.
        """
        from goodmem.errors import ConflictError

        if "content" not in payload or payload["content"] is None:
            raise ValueError("a memory needs `content`")
        if payload.get("key") is not None and not isinstance(payload["key"], str):
            raise ValueError(f"a memory key is text, got {payload['key']!r}")
        reserved = {"mas_version", "mas_agent", "mas_memory", _TYPED} & set(payload.get("metadata") or {})
        if reserved:
            raise ValueError(f"the metadata field(s) {sorted(reserved)} are kept by the memory")
        content = payload["content"]
        is_object = isinstance(content, dict)
        # JSON converts numeric dict keys to strings. Sort by the names readers
        # will actually see, including when a dict mixes numeric and string keys.
        text = _ordered_json(json.dumps(content)) if is_object else text_of(content)
        key = payload.get("key")
        metadata = dict(payload.get("metadata") or {})
        source = payload.get("source")
        metadata["source"] = "manual" if source in (None, "") else source
        if key:
            metadata["mas_key"] = key
        metadata.update(self._scope)
        memory_id = self._memory_id(key)
        memory = existing.get(memory_id) if memory_id else None
        if memory is None:
            try:
                return client.memories.create(
                    space_id=str(self.space_id), memory_id=memory_id, original_content=text, metadata=_encoded(metadata)
                )
            except ConflictError:
                # A replay or concurrent writer can reach this ID first. Verify the
                # winner's content and metadata before accepting it as the same fact.
                if memory_id is None:
                    raise
                memory = client.memories.get(id=memory_id, include_content=True)
        stored_metadata = _decoded(memory.metadata)
        # Earlier writes could persist an explicit null or empty source.
        if "source" in stored_metadata and stored_metadata["source"] in (None, ""):
            stored_metadata = {**stored_metadata, "source": "manual"}
        # Older seed loaders supplied the key as provenance for unsourced seeds.
        # Accept that value on replay only when the caller gives no provenance.
        if key and source in (None, "") and stored_metadata.get("source") == key:
            metadata["source"] = key
        version = stored_metadata.get("mas_version", 1)
        if isinstance(version, float) and version.is_integer():
            version = int(version)  # a memory written without exact types: GoodMem keeps every number as a double
        if not isinstance(version, int) or isinstance(version, bool):
            version = 1  # set by something else: it counts as the first
        stored_metadata = {k: v for k, v in stored_metadata.items() if k != "mas_version"}
        if stored_metadata != metadata or not _matches_seed_content(memory.original_content, text, is_object=is_object):
            if not replace:
                if version > 1:  # the agent rewrote this fact since it was seeded: its version stands
                    return memory
                raise ValueError(f"GoodMem seed {key!r} already exists with different content or metadata")
            return self._rewrite(client, memory, memory_id, text, {**metadata, "mas_version": version + 1})
        return memory

    def _rewrite(self, client: Goodmem, old: Memory, memory_id: str, text: str, metadata: dict[str, Any]) -> Memory:
        """Replace a memory. GoodMem has no update: delete, then create, then wait until the new one is indexed.

        If the create fails, or the new memory fails to index, or the wait ends or breaks, the old memory is put back
        and the error is raised, so the fact is not lost to a failed rewrite. If putting it back fails too, the error
        says the fact is lost."""
        from goodmem.errors import NotFoundError

        old_text = old.original_content
        if isinstance(old_text, bytes):  # the service returns the text as bytes; create() takes text
            old_text = old_text.decode()
        old_metadata = dict(old.metadata or {})
        client.memories.delete(id=memory_id)
        try:
            created = client.memories.create(
                space_id=str(self.space_id), memory_id=memory_id, original_content=text, metadata=_encoded(metadata)
            )
            return self._wait_indexed(client, created)
        except Exception as exc:
            try:
                try:  # the failed replacement may exist (it was created, then failed to index): free its id
                    client.memories.delete(id=memory_id)
                except NotFoundError:
                    pass
                client.memories.create(
                    space_id=str(self.space_id), memory_id=memory_id, original_content=old_text, metadata=old_metadata
                )
            except Exception as restore:
                raise RuntimeError(
                    f"GoodMem lost memory {metadata.get('mas_key')!r}: the rewrite failed ({exc!r}) and so did "
                    f"putting the old one back ({restore!r})"
                ) from exc
            raise

    def _wait_indexed(self, client: Goodmem, memory: Memory) -> Memory:
        """Poll one memory until it is indexed. Raises on a reported failure, a read that fails, or two minutes."""
        deadline = monotonic() + 120
        while not self._indexed(memory.memory_id, memory.processing_status):
            if monotonic() >= deadline:
                raise TimeoutError(f"GoodMem memory {memory.memory_id} is still indexing")
            sleep(0.5)
            item = client.memories.batch_get(memory_ids=[memory.memory_id]).results[0]
            if not item.success or item.memory is None:
                raise RuntimeError(f"GoodMem could not read the indexing status for {memory.memory_id}")
            memory = item.memory
        return memory

    @staticmethod
    def _indexed(memory_id: str, status: str | None) -> bool:
        """Return whether a memory is indexed, raising on a reported failure."""
        if status == "FAILED":
            raise RuntimeError(f"GoodMem failed to index memory {memory_id}")
        return status == "COMPLETED"

    def write_many(self, payloads: Iterable[dict[str, Any]]) -> list[str]:
        """Write seeds: a named seed that exists with other content is an error, so a changed seed is noticed.

        See `_write` for the details; `write_memory` is the same call that replaces instead.
        """
        return [key for key, _ in self._write(payloads, replace=False)]

    def _write(self, payloads: Iterable[dict[str, Any]], *, replace: bool) -> list[tuple[str, int]]:
        """Write memories and wait for GoodMem to finish indexing them.

        Earlier writes can persist if a later write or the indexing wait fails.
        Retrying a named seed reuses its ID and checks its content and metadata.
        JSON object field order is ignored. Text is compared byte for byte.
        Retrying an unkeyed write can create another memory.

        Args:
            payloads: Memory payloads in the format accepted by `write_memory`.

        Returns:
            Each key in input order with its version. Unkeyed writes return their server-assigned UUIDs.

        Raises:
            ValueError: An existing named seed has different content or metadata.
            RuntimeError: A batch lookup fails for a seed or indexing reports failure.
            TimeoutError: Memories are still pending when the polling deadline expires.
        """
        seeds = list(payloads)
        keys: list[tuple[str, int]] = []
        with self._client() as client:
            pending = set()
            for start in range(0, len(seeds), 100):
                group = seeds[start : start + 100]
                existing = self._existing_seeds(client, group)
                for payload in group:
                    memory = self._store(client, payload, existing, replace=replace)
                    version = _decoded(memory.metadata).get("mas_version", 1)
                    keys.append((payload.get("key") or memory.memory_id, version))
                    if not self._indexed(memory.memory_id, memory.processing_status):
                        pending.add(memory.memory_id)

            # Indexing is asynchronous. Submit the whole profile before starting
            # the two-minute polling window so seeds can be indexed together.
            deadline = monotonic() + 120
            while pending:
                if monotonic() >= deadline:
                    raise TimeoutError(f"{len(pending)} GoodMem memories are still indexing")
                sleep(0.5)
                # Bound each request regardless of how many seeds the agent declares.
                ids = list(pending)
                for start in range(0, len(ids), 100):
                    batch = client.memories.batch_get(memory_ids=ids[start : start + 100])
                    for item in batch.results:
                        if not item.success or item.memory is None:
                            raise RuntimeError(f"GoodMem could not read the indexing status for {item.memory_id}")
                        memory = item.memory
                        if self._indexed(memory.memory_id, memory.processing_status):
                            pending.discard(memory.memory_id)
        return keys

    def write_memory(self, memory_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Store one memory and wait until its indexing status is complete.

        A key that exists with other content or metadata is replaced (the memory contract's rewrite), and its
        version moves on. `write_many` is stricter: it is for seeds, and refuses a changed one.

        Args:
            memory_type: Must be `"semantic"`.
            payload: Requires `content` (text, message parts, or a JSON-serializable
                dict). Message parts contribute their text. Optional fields are
                `key`, `metadata`, and `source`. A missing, null, or empty source
                defaults to `"manual"`. The top-level source and nonempty key take
                precedence over the corresponding metadata entries, `source` and `mas_key`.

        Returns:
            A write receipt with status `"ok"`, the supplied key or new memory
            UUID, and its version: 1 for a new memory, one more after each rewrite of a key.
            Writing a key again with the same content and metadata changes nothing.

        Raises:
            ValueError: The memory type is unsupported.
            RuntimeError: GoodMem reports an indexing failure or a failed status lookup.
            TimeoutError: Indexing is still pending at the polling deadline.
        """
        if memory_type != "semantic":
            raise ValueError("GoodMem supports semantic memory")
        ((key, version),) = self._write([payload], replace=True)
        return {"status": "ok", "key": key, "version": version}

    def delete_memory(self, memory_type: str, key: str) -> dict[str, Any]:
        """Delete one memory of this agent's named memory, by the key a search returned for it.

        The key is the `mas_key` the write gave, or the memory's UUID for a write without a key. A memory of another
        agent or another named memory in the same space is never deleted: it answers `deleted: false`, as a key that
        does not exist.

        Returns:
            `{"status": "ok", "key": key, "deleted": bool}`.
        """
        from goodmem.errors import NotFoundError

        if memory_type != "semantic":
            raise ValueError("GoodMem supports semantic memory")
        if not isinstance(key, str) or not key:
            raise ValueError("a memory key is non-empty text")
        candidates = [self._memory_id(key)]
        try:
            candidates.append(str(UUID(key)))  # a write without a key is known by the UUID GoodMem gave it
        except ValueError:
            pass
        with self._client() as client:
            for memory_id in dict.fromkeys(candidates):
                try:
                    memory = client.memories.get(id=memory_id)
                except NotFoundError:
                    continue
                stored = memory.metadata or {}
                if str(memory.space_id) != str(self.space_id):  # a memory of another space is not ours
                    continue
                if any(stored.get(name) != value for name, value in self._scope.items()):
                    continue
                client.memories.delete(id=memory_id)
                return {"status": "ok", "key": key, "deleted": True}
        return {"status": "ok", "key": key, "deleted": False}

    def read_memory(self, memory_type: str, query: dict[str, Any]) -> dict[str, Any]:
        """Search for relevant chunks in this provider's space.

        Args:
            memory_type: Must be `"semantic"`.
            query: `search` holds the query text. `limit` requests a number of
                chunks (default 6). Empty searches and nonpositive limits return
                an empty result without contacting GoodMem.

        Returns:
            A mapping with status `"ok"`, `items` in GoodMem's result order, and
            their `count`. Each item carries the parent memory's key (`mas_key` or
            the memory UUID), chunk text, and memory metadata with the relevance
            score. Multiple chunks can share a key. The adapter returns a single
            result set; `has_more` is true when `limit` cut it.

        Raises:
            ValueError: The type is unsupported or a chunk lacks its memory definition.
            RuntimeError: GoodMem reports a status other than inferred LLM
                capability or disabled summarization.
        """
        if memory_type != "semantic":
            raise ValueError("GoodMem supports semantic memory")
        search = _query_text(query.get("search", ""))
        try:
            limit = int(6 if query.get("limit") is None else query["limit"])
        except (TypeError, ValueError):
            raise ValueError(f"limit is a whole number, got {query['limit']!r}") from None
        if not search or limit <= 0:
            return {"status": "ok", "items": [], "count": 0, "has_more": False}
        size = min(limit + 1, _MAX_CHUNKS)  # one more than asked, to know whether the limit cut the answer
        unseen = False
        with self._client() as client:
            while True:
                items, raw = self._chunks(client, search, size)
                if len(items) >= limit + 1 or raw < size:  # enough, or the service gave all it has
                    break
                if size >= _MAX_CHUNKS:  # the cap is full of other chunks: more may exist that were not looked at
                    unseen = True
                    break
                # In a shared space other agents' chunks come back too and are dropped: ask for more.
                size = min(size * 4, _MAX_CHUNKS)
        more = len(items) > limit or unseen
        items = items[:limit]
        return {"status": "ok", "items": items, "count": len(items), "has_more": more}

    def _chunks(self, client: Goodmem, search: str, size: int) -> tuple[list[dict[str, Any]], int]:
        """This memory's chunks among the ``size`` the service returned, and how many the service returned."""
        events = client.memories.retrieve(
            message=search, space_ids=[str(self.space_id)], requested_size=size, fetch_memory=True, stream=False
        )
        # A chunk can arrive before its parent memory definition. Collect the
        # definitions first so every hit can recover its seed key and provenance.
        metadata_by_id = {
            memory.memory_id: _decoded(memory.metadata) for event in events if (memory := event.memory_definition)
        }
        items: list[dict[str, Any]] = []
        raw = 0
        for event in events:
            if status := event.status:
                details = status.details or {}
                # Raw chunk search can succeed without a summarization model.
                # Surface other statuses so a search failure is visible to callers.
                if status.code == "LLM_CAPABILITY_INFERRED" or (
                    status.code == "FEATURE_DISABLED" and details.get("feature") == "summarization"
                ):
                    continue
                raise RuntimeError(f"GoodMem retrieval reported {status.code}")
            hit = event.retrieved_item.chunk if event.retrieved_item else None
            if hit:
                raw += 1
                metadata = metadata_by_id.get(hit.chunk.memory_id)
                if metadata is None:
                    raise ValueError(f"GoodMem returned a chunk without its memory definition: {hit.chunk.memory_id}")
                if any(metadata.get(k) != v for k, v in self._scope.items()):
                    continue  # another agent's or memory's, in a shared space
                items.append(
                    {
                        "key": metadata.get("mas_key", hit.chunk.memory_id),
                        "content": hit.chunk.chunk_text.removesuffix("\n"),  # the chunker ends every chunk with one
                        "metadata": {**metadata, "relevance_score": hit.relevance_score},
                    }
                )
        return _tie_ordered(items), raw
