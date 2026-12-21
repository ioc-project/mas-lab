#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The secret generator conformance kit.

A secret generator makes the value of a secret: ``generate(ref, params) -> bytes``. It is pure (it returns the value and
touches no store), it never logs or echoes the value, and it states its parameters as a JSON Schema,
``PARAMS_SCHEMA``, which is the only check the caller makes on ``params`` before it calls ``generate``.

The kit calls it with the ``examples`` its ``PARAMS_SCHEMA`` lists (``[{}]`` when it lists none and takes no required
parameter). A generator with required parameters and no example is reported as not checked.

Run it from the command line, ``mas-ctl verify --plugin secret_generator ed25519-seed``, or in pytest::

    class TestMyGenerator(SecretGeneratorConformance):
        plugin_class = MyGenerator
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
import tempfile
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from unittest import mock

import jsonschema
from mas.runtime.secrets.ref import SecretRef
from mas.testkit.contracts.base import (
    Kit,
    PluginConformance,
    make_registry,
    params_examples,
    params_valid,
    refuses_unknown_param,
)

INVARIANTS, invariant = make_registry()

REF = SecretRef(name="kit-secret")

#: Params the kit gives a registered generator whose schema lists no example: it cannot guess a required one.
SAMPLES: dict[str, list[dict[str, Any]]] = {"identity-service-app": [{"org_key": {"secret": "kit-org-key"}}]}


class _FakeOrg:
    """An Identity Service org with no app yet: it makes a fresh key for each app it is asked to create."""

    def __init__(self, *_: Any) -> None:
        pass

    def app_names(self) -> list[str]:
        return []

    def create_app(self, name: str, _label: str) -> str:
        return f"{name}-{uuid.uuid4().hex}"


@contextlib.contextmanager
def _identity_service_world() -> Iterator[None]:
    """The outside a generator that calls a service needs: the org key bound as a secret, the service replaced."""
    from library_ioa.plugins.identity_service.app_generator import IdentityServiceAppGenerator
    from mas.testkit.mocks.identity import bound_secrets

    with bound_secrets({"kit-org-key": "kit-org-key-value"}):
        with mock.patch.object(IdentityServiceAppGenerator, "client_factory", _FakeOrg):
            yield


#: What a registered generator needs around it to run with no network: a context manager per generator name.
WORLDS: dict[str, Callable[[], contextlib.AbstractContextManager[None]]] = {
    "identity-service-app": _identity_service_world
}


@dataclass
class SecretGeneratorSubject:
    make: Callable[[], Any]
    name: str

    def schema(self) -> dict[str, Any]:
        return dict(self.make().PARAMS_SCHEMA)

    def examples(self) -> list[dict[str, Any]]:
        return params_examples(self.schema(), sample=SAMPLES.get(self.name))

    def call(self, params: dict[str, Any], plugin: Any = None) -> Any:
        with WORLDS.get(self.name, contextlib.nullcontext)():
            return (plugin or self.make()).generate(REF, dict(params))


@invariant("GE-01", "It declares its parameters as a valid JSON Schema (draft 7) for an object, in PARAMS_SCHEMA.")
def _declares(s: SecretGeneratorSubject) -> None:
    schema = s.schema()
    jsonschema.Draft7Validator.check_schema(schema)
    assert schema.get("type") == "object", f"PARAMS_SCHEMA describes {schema.get('type')!r}, not an object"


@invariant("GE-02", "Every example its schema lists is accepted by the schema.")
def _examples_valid(s: SecretGeneratorSubject) -> None:
    schema = s.schema()
    for params in s.examples():
        assert params_valid(schema, params), f"its own example {params} is refused by its PARAMS_SCHEMA"


invariant("GE-03", "The schema refuses a parameter the generator does not read, so a misspelled one is never ignored.")(
    refuses_unknown_param
)


@invariant("GE-04", "It returns non-empty bytes for every example.")
def _bytes(s: SecretGeneratorSubject) -> None:
    for params in s.examples():
        value = s.call(params)
        assert isinstance(value, bytes), f"{params}: it returned {type(value).__name__}, not bytes"
        assert value, f"{params}: it returned no bytes"


@invariant("GE-05", "Every call gives a fresh value: two calls, and two generators, never give the same one.")
def _fresh(s: SecretGeneratorSubject) -> None:
    for params in s.examples():
        first, second = s.make(), s.make()
        values = [s.call(params, first), s.call(params, first), s.call(params, second), s.call(params, s.make())]
        assert len(set(values)) == len(values), f"{params}: two calls gave the same value"


class _Reads(dict):
    """``os.environ`` as a generator sees it: the names it asks for are noted."""

    def __init__(self, data: dict[str, str]) -> None:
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


class _Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=1)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


@contextlib.contextmanager
def _watched() -> Iterator[tuple[io.StringIO, _Records, _Reads, str]]:
    """Run in an empty folder, with the output, the log and the environment watched."""
    out, records, env = io.StringIO(), _Records(), _Reads(dict(os.environ))
    root = logging.getLogger()
    old_level, old_cwd = root.level, os.getcwd()
    with tempfile.TemporaryDirectory(prefix="mas-kit-generator-") as folder:
        root.addHandler(records)
        root.setLevel(1)
        os.chdir(folder)
        try:
            with mock.patch.object(os, "environ", env):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    yield out, records, env, folder
        finally:
            os.chdir(old_cwd)
            root.setLevel(old_level)
            root.removeHandler(records)


@invariant("GE-06", "It never writes the value to the output or the log.")
def _no_echo(s: SecretGeneratorSubject) -> None:
    for params in s.examples():
        with _watched() as (out, records, _, _):
            value = s.call(params)
        seen = out.getvalue() + "\n".join(records.lines)
        assert value.decode("latin-1") not in seen, f"{params}: the value was printed or logged"


@invariant("GE-07", "It reads no environment variable and writes no file: it only returns the value.")
def _no_world(s: SecretGeneratorSubject) -> None:
    for params in s.examples():
        with _watched() as (_, _, env, folder):
            s.call(params)
            written = os.listdir(folder)
        assert not env.asked, f"{params}: it read the environment variable {env.asked[0]!r}"
        assert not written, f"{params}: it wrote {written[0]!r}"


KIT = Kit(INVARIANTS)
run_invariants = KIT.run


class SecretGeneratorConformance(PluginConformance):
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    kit = KIT

    subject_type = SecretGeneratorSubject
