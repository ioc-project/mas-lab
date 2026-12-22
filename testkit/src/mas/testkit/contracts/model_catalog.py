#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The model catalog conformance kit.

A model catalog says what is known of a model: its window, its price, the media it takes. The runtime and the
libraries read it at every call, so it must answer for any name, never raise, give a model one identity whatever name
reached it, and take new rows all or nothing. A fact it does not hold is ``None`` or empty, never a guess, and it
declares which facts it holds in ``capabilities``. It reads no environment variable and opens no connection.

Documents are ``kind: LlmModelCatalog`` (``spec.models``, ``extends`` for a fine-tune). Run the kit from the command
line, ``mas-ctl verify --plugin model_catalog standard``, or in pytest::

    class TestMyCatalog(ModelCatalogConformance):
        plugin_class = MyCatalog
"""

from __future__ import annotations

import os
import socket
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from unittest import mock

import jsonschema
from mas.runtime.contracts.model_catalog import CAPABILITIES, CatalogRowInvalid, ModelInfo
from mas.testkit.contracts.base import (
    Conformance,
    Kit,
    make_registry,
    params_examples,
    params_valid,
    refuses_unknown_param,
)

INVARIANTS, invariant = make_registry()

KNOWN = "kit-model"
ALIAS = "kit-model-alias"
GHOST = "kit-no-such-model-7f3a"
_ROW = {
    "context_window": 8192,
    "aliases": [ALIAS],
    "pricing": {"input_per_million_tokens": 1.5, "output_per_million_tokens": 6.0},
    "modalities": {"input": ["text", "image"], "output": ["text"]},
}


def document(**models: Mapping[str, Any]) -> dict[str, Any]:
    return {"apiVersion": "mas/v1", "kind": "LlmModelCatalog", "metadata": {"name": "kit"}, "spec": {"models": models}}


@dataclass
class ModelCatalogSubject:
    cls: Callable[[], Any]
    name: str
    params: dict[str, Any] | None = None

    def schema(self) -> dict[str, Any]:
        return dict(self.cls().PARAMS_SCHEMA)

    def examples(self) -> list[dict[str, Any]]:
        return params_examples(self.schema(), self.params)

    def build(self, params: dict[str, Any]) -> Any:
        return self.cls().from_spec(dict(params))

    def loaded(self, params: dict[str, Any]) -> Any:
        """A catalog that holds the kit's own row."""
        catalog = self.build(params)
        catalog.extend(document(**{KNOWN: _ROW}), source="kit")
        return catalog


@invariant(
    "MC-01",
    "It declares a valid JSON Schema for an object, its examples fit, and its capabilities are known.",
)
def _declares(s: ModelCatalogSubject) -> None:
    schema = s.schema()
    jsonschema.Draft7Validator.check_schema(schema)
    assert schema.get("type") == "object", f"PARAMS_SCHEMA describes {schema.get('type')!r}, not an object"
    for params in s.examples():
        assert params_valid(schema, params), f"its own example {params} is refused by its PARAMS_SCHEMA"
        caps = s.build(params).capabilities
        assert isinstance(caps, frozenset) and caps <= CAPABILITIES, (
            f"capabilities {sorted(caps)} are not in {sorted(CAPABILITIES)}"
        )


invariant("MC-02", "The schema refuses a parameter the catalog does not read, so a misspelled one is never ignored.")(
    refuses_unknown_param
)


@invariant(
    "MC-03",
    "info() answers a ModelInfo or None for any name, known or not, and never raises.",
)
def _total(s: ModelCatalogSubject) -> None:
    for params in s.examples():
        catalog = s.loaded(params)
        for name in (KNOWN, ALIAS, GHOST, "", None, " ", "a/b/c", "x" * 5000, "é中"):
            try:
                found = catalog.info(name)
            except Exception as exc:
                if type(exc).__name__ == "UnknownModel" and name not in (KNOWN, ALIAS):
                    continue  # a catalog built strict says so by name
                raise AssertionError(f"info({name!r}) raised {type(exc).__name__}: {exc}") from exc
            assert found is None or isinstance(found, ModelInfo), f"info({name!r}) answered {type(found).__name__}"
        assert catalog.info(KNOWN) is not None, "a row it was given is unknown to it"


@invariant("MC-04", "canonical() gives one id to every name of a model, is idempotent, keeps an unknown name.")
def _canonical(s: ModelCatalogSubject) -> None:
    for params in s.examples():
        catalog = s.loaded(params)
        assert catalog.canonical(KNOWN) == catalog.canonical(ALIAS) == KNOWN, "two names of one model have two ids"
        for names in ((KNOWN,), (ALIAS, GHOST), (GHOST, KNOWN), ("", GHOST), (None, "")):
            once = catalog.canonical(*names)
            assert isinstance(once, str), f"canonical{names} answered {type(once).__name__}"
            assert catalog.canonical(once) == once, f"canonical is not idempotent on {names}: {once!r}"
        assert catalog.canonical(GHOST) == GHOST, "an unknown name was changed"
        assert catalog.canonical(None, "") == "", "no name gave a name"


@invariant("MC-05", "extend() is atomic: a document with a bad row adds nothing, and says CatalogRowInvalid.")
def _atomic(s: ModelCatalogSubject) -> None:
    for params in s.examples():
        catalog = s.loaded(params)
        before = catalog.digest()
        bad = document(**{"kit-new": {"context_window": 4}, "kit-bad": {"extends": GHOST}})
        try:
            catalog.extend(bad, source="kit")
        except CatalogRowInvalid:
            pass
        else:
            raise AssertionError("a row that extends an unknown model was accepted")
        assert catalog.digest() == before, "a refused document changed the catalog"
        assert catalog.info("kit-new") is None, "the good row of a refused document was kept"
        added = catalog.extend(document(**{"kit-new": {"context_window": 4}}), source="kit")
        assert tuple(added) == ("kit-new",), f"extend answered {added!r}"


@invariant(
    "MC-06",
    "digest() is the same for two catalogs built the same way and moves when a row is added.",
)
def _digest(s: ModelCatalogSubject) -> None:
    for params in s.examples():
        first, second = s.loaded(params), s.loaded(params)
        assert isinstance(first.digest(), str), "digest() is not a string"
        assert first.digest() == second.digest(), "two catalogs built the same way have two digests"
        before = first.digest()
        first.extend(document(**{"kit-extra": {"context_window": 5}}), source="kit")
        assert first.digest() != before, "a row was added and the digest did not move"


@invariant(
    "MC-07",
    "alias() makes a name resolve to the model's entry, refuses an unknown model, keeps known names.",
)
def _alias(s: ModelCatalogSubject) -> None:
    for params in s.examples():
        catalog = s.loaded(params)
        assert catalog.alias("kit-served-as", KNOWN) is True, "a known model could not be given an alias"
        assert catalog.info("kit-served-as").name == catalog.info(KNOWN).name, "the alias is another model"
        assert catalog.alias("kit-served-ghost", GHOST) is False, "an alias of an unknown model was accepted"
        assert catalog.info("kit-served-ghost") is None, "an alias of an unknown model resolves"
        catalog.alias(KNOWN, "kit-served-as")
        assert catalog.info(KNOWN).name == KNOWN, "an alias took over the name of a known model"
        assert catalog.alias("kit-windowed", KNOWN, context_window=64) is True
        assert catalog.info("kit-windowed").context_window == 64, "the window of a served alias was not kept"
        assert catalog.info(KNOWN).context_window != 64, "the alias changed the model's window"


@invariant("MC-08", "A fact it declares is a real number; a fact it does not declare is None or empty.")
def _capabilities(s: ModelCatalogSubject) -> None:
    for params in s.examples():
        catalog = s.loaded(params)
        info, caps = catalog.info(KNOWN), catalog.capabilities
        if "windows" in caps:
            assert info.context_window == _ROW["context_window"], (
                "it declares windows and does not hold the window of its row"
            )
        else:
            assert info.context_window is None, "it does not declare windows and answers one"
        if "prices" in caps:
            assert info.pricing.get("input_per_million_tokens") == 1.5, "it declares prices and does not hold the price"
            assert all(isinstance(v, (int, float)) and v >= 0 for v in info.pricing.values()), "a price is not a rate"
        else:
            assert not info.pricing, "it does not declare prices and answers one"
        if "modalities" in caps:
            assert info.modalities is not None and "image" in info.modalities.get("input", ()), (
                "its modalities are lost"
            )
        else:
            assert info.modalities is None, "it does not declare modalities and answers them"


class _Reads(dict):
    def __init__(self, data: Mapping[str, str]) -> None:
        super().__init__(data)
        self.asked: list[str] = []

    def __getitem__(self, key: str) -> str:
        self.asked.append(key)
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        self.asked.append(key)
        return super().get(key, default)

    def __contains__(self, key: object) -> bool:
        self.asked.append(str(key))
        return super().__contains__(key)


def _no_socket(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("it opened a connection")


@invariant("MC-09", "It reads no environment variable, opens no connection and writes no file, to build or to answer.")
def _pure(s: ModelCatalogSubject) -> None:
    for params in s.examples():
        env, old = _Reads(dict(os.environ)), os.getcwd()
        with tempfile.TemporaryDirectory(prefix="mas-kit-model-catalog-") as folder:
            os.chdir(folder)
            try:
                with mock.patch.object(os, "environ", env), mock.patch.object(socket, "socket", _no_socket):
                    catalog = s.loaded(params)
                    catalog.info(KNOWN), catalog.canonical(ALIAS), catalog.digest()
                written = os.listdir(folder)
            finally:
                os.chdir(old)
        assert not env.asked, f"{params}: it read the environment variable {env.asked[0]!r}"
        assert not written, f"{params}: it wrote {written[0]!r}"


class DictCatalog:
    """A catalog held in a dict: what a lab uses to pin the facts of a test. It is the kit's reference."""

    PARAMS_SCHEMA = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"models": {"type": "object"}},
        "examples": [{}],
    }
    capabilities = frozenset({"windows", "prices", "modalities"})

    def __init__(self, models: Mapping[str, Mapping[str, Any]] | None = None) -> None:
        self._rows: dict[str, ModelInfo] = {}
        self._names: dict[str, str] = {}
        self.extend(document(**dict(models or {})), source="init")

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> DictCatalog:
        return cls(params.get("models"))

    @staticmethod
    def _info(name: str, row: Mapping[str, Any]) -> ModelInfo:
        modalities = row.get("modalities")
        return ModelInfo(
            name=name,
            aliases=tuple(str(a) for a in row.get("aliases") or ()),
            context_window=int(row["context_window"]) if row.get("context_window") else None,
            pricing=dict(row.get("pricing") or {}),
            modalities={k: tuple(v) for k, v in modalities.items()} if isinstance(modalities, Mapping) else None,
        )

    def info(self, model: str | None) -> ModelInfo | None:
        name = self._names.get(str(model or "").strip())
        return self._rows.get(name) if name else None

    def canonical(self, *names: str | None) -> str:
        for name in names:
            found = self.info(name)
            if found is not None:
                return found.name
        return next((str(n).strip() for n in names if n and str(n).strip()), "")

    def alias(self, alias: str, model: str, *, context_window: int | None = None) -> bool:
        found = self.info(model)
        name = str(alias or "").strip()
        if found is None or not name or name in self._names:
            return found is not None
        if context_window:
            self._rows[name] = ModelInfo(name=name, context_window=int(context_window), pricing=found.pricing)
            self._names[name] = name
        else:
            self._names[name] = found.name
        return True

    def extend(self, document: Mapping[str, Any], *, source: str = "") -> tuple[str, ...]:
        rows = ((document or {}).get("spec") or {}).get("models") or {}
        staged: dict[str, ModelInfo] = {}
        for name, row in rows.items():
            base = row.get("extends")
            if base and self.info(base) is None and base not in staged:
                raise CatalogRowInvalid(
                    str(name), "extends", f"{source}: model {name!r} extends {base!r}, which is unknown"
                )
            staged[str(name)] = self._info(str(name), row)
        for name, info in staged.items():
            self._rows[name] = info
            for known in (name, *info.aliases):
                self._names[known] = name
        return tuple(staged)

    def digest(self) -> str:
        import hashlib

        return hashlib.sha256(repr(sorted((n, repr(i)) for n, i in self._rows.items())).encode()).hexdigest()


def subject_for(cls: type, plugin_name: str, params: dict) -> ModelCatalogSubject:
    return ModelCatalogSubject(lambda: cls, plugin_name, params or None)


KIT = Kit(INVARIANTS)
run_invariants = KIT.run


class ModelCatalogConformance(Conformance):
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    kit = KIT

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> ModelCatalogSubject:
        assert self.plugin_class is not None, "set plugin_class"
        cls = self.plugin_class
        return ModelCatalogSubject(lambda: cls, self.plugin_name or cls.__name__)
