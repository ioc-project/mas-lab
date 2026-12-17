#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The built-in secret generators: output shape, required parameters, a fresh value each call, registry rows."""

from __future__ import annotations

import base64

import jsonschema
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mas.library.standard.plugins.secrets.file_store import DEFAULT_MAX_BYTES
from mas.library.standard.plugins.secrets.generators import Ed25519SeedGenerator, RandomBytesGenerator
from mas.runtime.registry import get_registry
from mas.runtime.secrets import SecretGenerator, SecretRef

REF = SecretRef(name="k")


def _accepts(generator: type, params: dict) -> bool:
    return jsonschema.Draft7Validator(generator.PARAMS_SCHEMA).is_valid(params)


def test_ed25519_seed_is_32_bytes_base64_that_loads_as_a_key_and_is_fresh() -> None:
    gen = Ed25519SeedGenerator()
    a, b = gen.generate(REF, {}), gen.generate(REF, {})
    assert a != b
    raw = base64.b64decode(a, validate=True)
    assert len(raw) == 32
    Ed25519PrivateKey.from_private_bytes(raw)


def test_ed25519_seed_schema_takes_no_parameter() -> None:
    assert _accepts(Ed25519SeedGenerator, {})
    assert not _accepts(Ed25519SeedGenerator, {"bytes": 32})


def test_random_bytes_has_the_size_and_encoding_asked_and_is_fresh() -> None:
    gen = RandomBytesGenerator()
    b64 = gen.generate(REF, {"bytes": 24, "encoding": "base64"})
    hexed = gen.generate(REF, {"bytes": 24, "encoding": "hex"})
    assert len(base64.b64decode(b64, validate=True)) == 24
    assert len(bytes.fromhex(hexed.decode())) == 24
    assert gen.generate(REF, {"bytes": 24, "encoding": "hex"}) != hexed


def test_random_bytes_schema_refuses_missing_or_bad_params() -> None:
    assert _accepts(RandomBytesGenerator, {"bytes": 8, "encoding": "hex"})
    assert _accepts(RandomBytesGenerator, {"bytes": DEFAULT_MAX_BYTES // 2, "encoding": "hex"})
    for params in (
        {},
        {"bytes": 8},
        {"encoding": "hex"},
        {"bytes": 0, "encoding": "hex"},
        {"bytes": True, "encoding": "hex"},
        {"bytes": "8", "encoding": "hex"},
        {"bytes": 8, "encoding": "base32"},
        {"bytes": 8, "encoding": "hex", "extra": 1},
        {"bytes": DEFAULT_MAX_BYTES // 2 + 1, "encoding": "hex"},  # its text would pass the store's size cap
    ):
        assert not _accepts(RandomBytesGenerator, params), params


def test_the_largest_random_bytes_text_is_one_the_file_store_reads() -> None:
    text = RandomBytesGenerator().generate(REF, {"bytes": DEFAULT_MAX_BYTES // 2, "encoding": "hex"})
    assert len(text) <= DEFAULT_MAX_BYTES


def test_the_builtins_are_registered_secret_generators_that_meet_the_contract() -> None:
    registry = get_registry()
    assert {"ed25519-seed", "random-bytes"} <= set(registry.list_names("secret_generator"))  # other libraries add more
    for name in ("ed25519-seed", "random-bytes"):
        (entry,) = registry.entries_named(name, "secret_generator")
        assert isinstance(entry.resolve().load_class()(), SecretGenerator)
