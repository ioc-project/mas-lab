#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The secret_generator kit is mutation-tested: each broken generator turns its named invariant red; real ones pass."""

from __future__ import annotations

import logging
import os

import pytest
from mas.library.standard.plugins.secrets.generators import Ed25519SeedGenerator, RandomBytesGenerator
from mas.testkit.contracts.secret_generator import (
    INVARIANTS,
    SecretGeneratorConformance,
    SecretGeneratorSubject,
    run_invariants,
)

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["size"],
    "properties": {"size": {"type": "integer", "minimum": 1}},
    "examples": [{"size": 8}],
}


class Good:
    PARAMS_SCHEMA = SCHEMA

    def generate(self, ref, params):
        return os.urandom(params["size"])


class BadSchema(Good):
    PARAMS_SCHEMA = {"type": "object", "required": 5}


class WrongExample(Good):
    PARAMS_SCHEMA = {**SCHEMA, "examples": [{"size": 0}]}


class AcceptsAnything(Good):
    PARAMS_SCHEMA = {**SCHEMA, "additionalProperties": True}


class NeedsParamsNoExample(Good):
    PARAMS_SCHEMA = {k: v for k, v in SCHEMA.items() if k != "examples"}


class Constant(Good):
    def generate(self, ref, params):
        return b"x" * params["size"]


class Empty(Good):
    def generate(self, ref, params):
        return b""


class Text(Good):
    def generate(self, ref, params):
        return os.urandom(params["size"]).hex()


class SharedState(Good):
    """One value for every instance: the first call's value is kept on the class."""

    cached: bytes | None = None

    def generate(self, ref, params):
        type(self).cached = type(self).cached or os.urandom(params["size"])
        return type(self).cached


class Logs(Good):
    def generate(self, ref, params):
        value = os.urandom(params["size"])
        logging.getLogger("mutant").warning("made %s", value.decode("latin-1"))
        return value


class Prints(Good):
    def generate(self, ref, params):
        value = os.urandom(params["size"])
        print(value.decode("latin-1"))
        return value


class ReadsEnv(Good):
    def generate(self, ref, params):
        return os.getenv("MUTANT_SEED", "seed").encode() + os.urandom(params["size"])


class WritesFile(Good):
    def generate(self, ref, params):
        value = os.urandom(params["size"])
        with open("generated", "wb") as handle:
            handle.write(value)
        return value


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(SecretGeneratorSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (BadSchema, "GE-01"),
    (WrongExample, "GE-02"),
    (AcceptsAnything, "GE-03"),
    (Empty, "GE-04"),
    (Text, "GE-04"),
    (Constant, "GE-05"),
    (SharedState, "GE-05"),
    (Logs, "GE-06"),
    (Prints, "GE-06"),
    (ReadsEnv, "GE-07"),
    (WritesFile, "GE-07"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_a_generator_that_needs_parameters_and_lists_no_example_is_not_checked() -> None:
    assert verdict(NeedsParamsNoExample, "GE-04") == "skip"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestEd25519SeedConformance(SecretGeneratorConformance):
    plugin_class = Ed25519SeedGenerator


class TestRandomBytesConformance(SecretGeneratorConformance):
    plugin_class = RandomBytesGenerator


def test_the_kit_restores_the_process() -> None:
    env, cwd, handlers = os.environ, os.getcwd(), list(logging.getLogger().handlers)
    run_invariants(SecretGeneratorSubject(Good, "good"))
    assert os.environ is env and os.getcwd() == cwd and logging.getLogger().handlers == handlers
