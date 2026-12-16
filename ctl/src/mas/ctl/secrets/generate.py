#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``secrets.generate``: which secrets ctl creates when they are missing, and with which generator plugin.

A generator is a ``secret_generator`` plugin found by name in the registry, so a third-party one is used by naming it.
Ctl alone calls it, to write the file store. Errors name the entry and the parameter, never a value.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import jsonschema
from mas.runtime.secrets import SecretGenerator, SecretRef, SecretRefError

GENERATOR_TYPE = "secret_generator"


@dataclass(frozen=True)
class GenerateEntry:
    """One ``secrets.generate`` item: secret *name*, generator plugin *type*, its *params*."""

    name: str
    type: str
    params: dict[str, Any] = field(default_factory=dict)


def known_generators() -> list[str]:
    from mas.runtime.registry import get_registry

    return get_registry().list_names(GENERATOR_TYPE)


def generator_for(type_name: str) -> SecretGenerator:
    """The generator plugin named *type_name* (a URN or shortcut), or ``SecretRefError`` naming the known ones."""
    from mas.runtime.registry import get_registry

    hits = get_registry().entries_named(type_name, GENERATOR_TYPE) if isinstance(type_name, str) else []
    if len(hits) != 1:
        known = ", ".join(known_generators()) or "none installed"
        why = "names more than one plugin" if hits else "is not a secret generator"
        raise SecretRefError(f"{type_name!r} {why}; known generators: {known}")
    generator = hits[0].resolve().load_class()()
    if not isinstance(generator, SecretGenerator):
        raise SecretRefError(f"{type_name!r} has no generate(ref, params)")
    return generator


def make_value(name: str, type_name: str, params: Mapping[str, Any] | None = None) -> bytes:
    """Run the generator on secret *name*, after its ``PARAMS_SCHEMA`` accepted *params*. The bytes are the caller's."""
    generator = generator_for(type_name)
    try:
        jsonschema.validate(dict(params or {}), generator.PARAMS_SCHEMA, cls=jsonschema.Draft7Validator)
    except jsonschema.ValidationError as exc:
        raise SecretRefError(f"generator {type_name!r} for {name!r}: params {exc.message}") from None
    value = generator.generate(SecretRef(name=name), dict(params or {}))
    if not isinstance(value, (bytes, bytearray)) or not value:
        raise SecretRefError(f"generator {type_name!r} for {name!r} returned no bytes")
    return bytes(value)


def parse_generate(raw: list[dict[str, Any]] | None) -> tuple[GenerateEntry, ...]:
    """The entries of a ``secrets.generate`` list that the config schema accepted (shape, required ``type``)."""
    entries = tuple(GenerateEntry(i["name"], i["type"], dict(i.get("params") or {})) for i in raw or ())
    names = [e.name for e in entries]
    if dupes := sorted({n for n in names if names.count(n) > 1}):
        raise SecretRefError(f"secrets.generate lists a name twice: {', '.join(dupes)}")
    return entries
