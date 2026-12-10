#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Import what a spec names, once, on the thread that starts the run, before the run's threads start.

A run thread that first imports a plugin tree can deadlock with another thread entering the same tree at a
different module (``deadlock detected by _ModuleLock``). So nothing is imported at process start: when a
run is set up, :func:`import_for_spec` walks its documents (agent, MAS, infra), finds every string that names
a registered plugin, adds the plugin each runtime slot defaults to, and imports exactly those modules (and
their ``warm`` modules) under one lock. A plugin the spec does not name is never imported.

The ``mas.ctl`` entry modules below are imported by name too: they import each other in a cycle, and two
threads first entering at different ones wait on each other (this is what the old whole-package walk hid).
"""

from __future__ import annotations

import dataclasses
import importlib
import logging
import sys
from collections.abc import Iterator
from typing import Any

from mas.runtime.registry import PluginRegistry, get_registry, import_guard

logger = logging.getLogger(__name__)

ENTRY_MODULES = (
    "mas.ctl.compose.runner",
    "mas.ctl.session.bootstrap",
    "mas.ctl.benchmark.runner",
    "mas.ctl.adapters.obs.factory",
    "mas.ctl.overlay.canvas",
    "mas.ctl.cli.obs_flags",
)

_MAX_NAME = 120

# Free text and labels: a plugin name found there is not a reference to the plugin.
NOT_REFERENCES = frozenset({"description", "prompt", "instructions", "system_prompt", "tags", "id"})


def _strings(node: Any, seen: set[int] | None = None, skip: frozenset[str] = frozenset()) -> Iterator[str]:
    seen = set() if seen is None else seen
    if isinstance(node, str):
        if len(node) <= _MAX_NAME and "\n" not in node:
            yield node
        return
    if id(node) in seen:
        return
    if dataclasses.is_dataclass(node) and not isinstance(node, type):
        seen.add(id(node))
        node = {f.name: getattr(node, f.name) for f in dataclasses.fields(node)}
    elif callable(getattr(node, "model_dump", None)):
        seen.add(id(node))
        try:
            node = node.model_dump()
        except Exception:
            return
    if isinstance(node, dict):
        seen.add(id(node))
        for key, value in node.items():
            if key in skip:
                continue
            yield from _strings(key, seen, skip)
            yield from _strings(value, seen, skip)
    elif hasattr(node, "__dict__") and type(node).__module__.split(".")[0] in ("mas", "library_ioa"):
        seen.add(id(node))
        yield from _strings(vars(node), seen, skip)
    elif isinstance(node, (list, tuple, set, frozenset)):
        seen.add(id(node))
        for item in node:
            yield from _strings(item, seen, skip)


def _index(registry: PluginRegistry) -> dict[str, list[Any]]:
    index: dict[str, list[Any]] = {}
    for entry in registry.all_entries():
        names = {entry.urn, *entry.shortcuts, *(entry.attributes.get("deprecated_names") or ())}
        names.update(alias for alias, urn in registry.all_aliases().items() if urn == entry.urn)
        for name in names:
            key = str(name).strip().lower()
            if key:
                index.setdefault(key, []).append(entry)
    return index


def plugins_named_by(registry: PluginRegistry, *docs: Any, skip: frozenset[str] = frozenset()) -> list[Any]:
    """The registered plugins the documents name, plus the default plugin of every runtime slot.

    A value under a key in *skip* is not read (free text and labels that may equal a plugin name by chance).
    """
    index = _index(registry)
    found: dict[str, Any] = {}
    for spec_key in registry.runtime_spec_keys():
        try:
            default = registry.default_for(spec_key)
        except Exception:
            continue
        for entry in index.get(str(default).strip().lower(), ()):
            found[entry.urn] = entry
    for text in _strings(list(docs), skip=skip):
        key = text.strip().lower()
        for candidate in (key, key.split("@", 1)[0]):
            for entry in index.get(candidate, ()):
                found[entry.urn] = entry
    return [found[urn] for urn in sorted(found)]


def _import(module: str, *, optional: bool = False) -> None:
    if module in sys.modules:
        return
    try:
        importlib.import_module(module)
    except MemoryError:
        raise
    except ImportError:
        if not optional:
            logger.warning("could not import %s", module, exc_info=True)
    except Exception:
        logger.warning("could not import %s", module, exc_info=True)


def import_for_spec(*docs: Any, registry: PluginRegistry | None = None) -> list[str]:
    """Import the ctl entry modules and the plugins *docs* name; the plugin modules imported by this call.

    A plugin whose requirements are missing is skipped: it fails with its own message when the run uses it.
    """
    registry = registry or get_registry()
    imported: list[str] = []
    with import_guard():
        for module in ENTRY_MODULES:
            _import(module)
        modules: set[str] = set()
        warm: set[str] = set()
        for entry in plugins_named_by(registry, *docs):
            for variant in entry.variants.values():
                if variant.module and not variant.missing_requires():
                    modules.add(variant.module)
                    warm.update(variant.warm)
        for module in sorted(modules):
            fresh = module not in sys.modules
            _import(module)
            if fresh and module in sys.modules:
                imported.append(module)
        for module in sorted(warm):
            _import(module, optional=True)
    return imported


def check_plugins_available(documents: dict[str, Any], registry: PluginRegistry | None = None) -> None:
    """Fail before any run when a document names a plugin that cannot load here; nothing is imported.

    *documents* maps a label (a scenario id) to its resolved configuration. A plugin is unavailable when none of
    its variants has its module and requirements installed. One error lists every label, plugin and missing
    module, so a missing library is found at the start, not partway through a batch.
    """
    registry = registry or get_registry()
    problems: list[str] = []
    for label, doc in documents.items():
        for entry in plugins_named_by(registry, doc, skip=NOT_REFERENCES):
            missing = [v.unavailable() for v in entry.variants.values()]
            if entry.variants and all(missing):
                problems.append(f"  {label}: plugin {entry.urn!r} needs {missing[0]!r}, which is not installed")
    if problems:
        raise ValueError(
            "plugins that cannot load here (install the library or change the scenario):\n" + "\n".join(problems)
        )
