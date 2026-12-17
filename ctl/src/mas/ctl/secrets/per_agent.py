#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``{per_agent_secret: NAME}`` in the params of an ``Identity`` record: one secret for each agent that uses the record.

For agent ``worker-17`` the reference binds to the plain ``{secret: NAME-worker-17}``. The runtime only ever sees the
plain reference. When the workspace ``secrets.generate`` lists ``NAME``, each derived name that is still missing is made
by that entry's generator plugin, once, before the run starts. Ctl alone does this; no secret is read, and no value is
held, logged or returned. A derived name is ``NAME``, ``-``, and the lowercased agent id, so a group of ``count: 1000``
needs no list of names anywhere.

The marker is its own key, not a flag beside ``secret:``, because a mapping with a ``secret`` key is a secret slot that
the runtime's manifest check owns.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from mas.ctl.secrets.generate import GenerateEntry
from mas.runtime.secrets import SecretError, SecretRefError


@dataclass(frozen=True)
class Generation:
    """The file store the process uses and the ``secrets.generate`` entries it may make secrets from."""

    directory: Path
    entries: tuple[GenerateEntry, ...]


_ACTIVE: Generation | None = None


def set_generation(generation: Generation | None) -> None:
    """Remember the store ``build_resolver`` built, so the secrets of a bound session can be made in it."""
    global _ACTIVE
    _ACTIVE = generation


def with_generator(name: str, type_name: str) -> Generation | None:
    """The active store with one more ``generate`` entry, unless the operator already listed *name*.

    ``None`` when the process has no file store, or already lists *name*: ``ensure`` then uses the active one.
    """
    if _ACTIVE is None or any(e.name == name for e in _ACTIVE.entries):
        return None
    return Generation(_ACTIVE.directory, (*_ACTIVE.entries, GenerateEntry(name, type_name)))


def ensure(made: Mapping[str, tuple[str, str]], generation: Generation | None = None) -> int:
    """Make each derived secret that is missing, by the ``secrets.generate`` entry of its base name. Returns the count.

    A base name no entry lists is the operator's to supply: nothing is made and a missing file is reported by the
    layer at start. With no store known (the env store, a test) nothing is made.
    """
    generation = generation or _ACTIVE
    if generation is None or not made:
        return 0
    from mas.ctl.secrets.generate import generator_for
    from mas.ctl.secrets.write import generate_file_secret

    by_base = {e.name: e for e in generation.entries}
    created = 0
    for name, (_agent, base) in made.items():
        entry = by_base.get(base)
        if entry is None:
            continue
        generator_for(entry.type)
        try:
            if generate_file_secret(generation.directory, name, entry.type, entry.params) == "created":
                created += 1
        except (PermissionError, SecretError) as exc:
            raise SecretRefError(f"secrets.generate cannot write {name!r}: {exc}") from None
    return created
