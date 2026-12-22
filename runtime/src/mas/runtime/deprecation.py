#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The deprecation registry: the rows of ``deprecations.yaml`` and the warnings that read them.

Every warning about a deprecated thing reads its text from the registry, and ``docs/references/deprecations.md`` is
generated from it. A row says what is deprecated, what replaces it, the version that deprecated it (``since``) and
the first version that no longer accepts it (``removal``). A test fails when the installed version reaches a
``removal`` whose row is still there: delete the old code and the row together.

Adding a deprecation is one row in ``deprecations.yaml`` and one :func:`warn_deprecated_once` call at the place that
still accepts the old form.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger("mas.runtime")


@dataclass(frozen=True)
class Deprecation:
    """One deprecated thing. ``removal=None`` means it is kept on purpose and has no removal date."""

    id: str
    area: str  # manifest | flag | plugin | lab | api
    what: str
    replacement: str
    since: str
    removal: str | None
    docs: str = ""  # a docs path such as ``manifests/infra.md#pipeline``

    def message(self, detail: str = "") -> str:
        """``Deprecated since 0.3, removed in 0.5: <what>. <Replacement>.``, then *detail* (where it was seen)."""
        when = (
            f"since {self.since}, removed in {self.removal}"
            if self.removal
            else f"since {self.since}, no removal planned"
        )
        use = self.replacement[:1].upper() + self.replacement[1:]
        return " ".join(part for part in (f"Deprecated {when}: {self.what}. {use}.", detail) if part)


@lru_cache(maxsize=1)
def registry() -> dict[str, Deprecation]:
    """The rows of ``deprecations.yaml``, checked against ``deprecations.schema.yaml``, by id."""
    import yaml
    from jsonschema import Draft202012Validator

    here = Path(__file__).parent  # next to this module, so a script may load it by path (docs generation)
    document = yaml.safe_load((here / "deprecations.yaml").read_text(encoding="utf-8"))
    schema = yaml.safe_load((here / "deprecations.schema.yaml").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(document)
    defaults = document["spec"]["defaults"]
    table: dict[str, Deprecation] = {}
    for raw in document["spec"]["rows"]:
        row = Deprecation(
            id=raw["id"],
            area=raw["area"],
            what=raw["what"],
            replacement=raw["replacement"],
            since=raw.get("since", defaults["since"]),
            removal=raw["removal"] if "removal" in raw else defaults["removal"],
            docs=raw.get("docs", ""),
        )
        if row.id in table:
            raise ValueError(f"duplicate deprecation id {row.id!r}")
        table[row.id] = row
    return table


def __getattr__(name: str) -> dict[str, Deprecation]:
    """``DEPRECATIONS`` is :func:`registry`, read on first use: importing this module reads no file."""
    if name == "DEPRECATIONS":
        return registry()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def deprecation(id: str) -> Deprecation:
    """The registry row for *id*. An unknown id is a bug in the caller, not a user error."""
    try:
        return registry()[id]
    except KeyError:
        raise KeyError(f"unknown deprecation id {id!r}; add it to deprecations.yaml") from None


def deprecation_message(id: str, detail: str = "") -> str:
    """The standard warning text for *id*; *detail* says where it was seen."""
    return deprecation(id).message(detail)


_warned: set[tuple[str, str]] = set()


def warn_deprecated_once(id: str, detail: str = "", *, key: str = "") -> None:
    """Log the warning for *id* once per process for each distinct *key* (default: the detail)."""
    mark = (id, key or detail)
    if mark not in _warned:
        _warned.add(mark)
        logger.warning(deprecation_message(id, detail))


def warn_once(key: str, message: str) -> None:
    """Log *message* once per process for *key*. For warnings that are not deprecations."""
    mark = ("", key)
    if mark not in _warned:
        _warned.add(mark)
        logger.warning(message)


def reset_deprecation_warnings() -> None:
    """Test helper: allow every deprecation warning again."""
    _warned.clear()
