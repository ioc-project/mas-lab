#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Read ``spec.context_manager`` for plugins (lenient: malformed → empty binding)."""

from __future__ import annotations

from typing import Any

from mas.library.standard.lib.object_store.filesystem import FilesystemObjectStore
from mas.runtime.contracts.object_store import new_object_store
from mas.runtime.spec.plugin_binding import normalize_plugin_binding_lenient

_SUMMARISING_TYPES = frozenset({"summarising", "summarizing"})


def is_summarising_context_manager(cm: dict[str, Any] | str | None) -> bool:
    binding = normalize_plugin_binding_lenient(cm, field="spec.context_manager")
    type_name = str(binding.get("type") or "").strip().lower().replace("_", "-")
    return type_name in _SUMMARISING_TYPES


def context_manager_spec(manifest: dict | None) -> dict[str, Any]:
    spec = (manifest or {}).get("spec") or {}
    return normalize_plugin_binding_lenient(spec.get("context_manager"), field="spec.context_manager")


def configure_archive_store(store: Any, ctx: Any, manifest: dict | None = None) -> None:
    """Apply execution-artefact archive settings from ``ctx`` (not agent spec).

    ``manifest`` is accepted so call sites stay unchanged; archive path and
    watermark never come from ``spec.context_manager.params``.
    """
    _ = manifest
    configure = getattr(store, "configure", None)
    if not callable(configure):
        return
    path = getattr(ctx, "archive_dir", None) or ""
    watermark = getattr(ctx, "archive_watermark_bytes", None)
    max_bytes = getattr(ctx, "archive_max_bytes", None)
    ref = getattr(ctx, "store_ref", None)
    objects = None
    if ref:
        if getattr(store, "object_store", None) is None:
            objects = new_object_store(ref)
    elif path and (getattr(store, "persist_dir", "") != str(path) or getattr(store, "object_store", None) is None):
        objects = FilesystemObjectStore(path)
    configure(
        persist_dir=str(path) if path else None,
        object_store=objects,
        memory_watermark_bytes=int(watermark) if watermark is not None else None,
        max_bytes=max_bytes,
        on_overflow=getattr(ctx, "archive_on_overflow", None),
    )
