#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The settings of one run: the values that change what a run does, held per job and never read from the process.

A run's model address, cache path, pacing, retries and the like used to be read from the host environment
(:mod:`mas.runtime.hostenv`, one dictionary per process) or from module globals, so two jobs in one process,
a daemon serving two campaigns with different models, overwrote each other. Here they are a plain mapping:

* ``mas-ctl`` and ``mas-lab`` read the environment ONCE, at the command line, as a last-minute override
  (:func:`from_host`), and put the result in the job's spec (``settings``) next to everything else the job names.
* A job runs inside :func:`using`, which holds its settings in a context variable. Code reads them with
  :func:`get`. A thread that :func:`mas.runtime.aio.new_thread` starts has an empty context and sees the process
  default (:func:`install_default`, set once by an entry point), which is the right value for a program with one job.

Library and runtime code never reads the environment: the host environment stays at the entry points, for a
daemon's own address, logging and the allowlist a child process is given.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType

#: Keys beyond the ``MAS_LLM_`` family that change a run (the model, the OpenAI-compatible address, the skill
#: implementation and state, offline evaluation) and the connection names a shell has always been able to set:
#: the last fallback of the ClickHouse, Neo4j and OTLP resolvers, after the spec.
RUN_KEYS = frozenset(
    "MAS_CTL_MODEL OPENAI_BASE_URL OPENAI_API_BASE MAS_SKILL_IMPL MAS_SKILL_STATE_DIR MAS_MCE_OFFLINE "
    "CLICKHOUSE_HOST CLICKHOUSE_PORT CLICKHOUSE_USER CLICKHOUSE_DATABASE NEO4J_URI NEO4J_USER NEO4J_DB_AGENT "
    "OTEL_EXPORTER_OTLP_ENDPOINT".split()
)
RUN_PREFIX = "MAS_LLM_"

_EMPTY: Mapping[str, str] = MappingProxyType({})
_DEFAULT: Mapping[str, str] = _EMPTY
_CURRENT: ContextVar[dict[str, str] | Mapping[str, str] | None] = ContextVar("mas_run_settings", default=None)


def is_run_key(name: str) -> bool:
    """True for a variable whose value changes a run."""
    return name in RUN_KEYS or name.startswith(RUN_PREFIX)


def from_host(host: Mapping[str, str]) -> dict[str, str]:
    """The run settings in a host environment: the declared keys with a value. For an entry point to read once."""
    return {name: str(value) for name, value in host.items() if is_run_key(name) and str(value or "").strip()}


def install_default(values: Mapping[str, str] | None) -> None:
    """The settings a program with no job context uses (``None`` clears them). Called once, by an entry point."""
    global _DEFAULT
    _DEFAULT = MappingProxyType(dict(values)) if values else _EMPTY


def snapshot() -> dict[str, str]:
    """The settings in force here: the job's, else the process default."""
    current = _CURRENT.get()
    return dict(_DEFAULT if current is None else current)


def get(name: str, default: str = "") -> str:
    """One setting, or *default* when it is not set."""
    current = _CURRENT.get()
    return str((_DEFAULT if current is None else current).get(name, default))


def add(values: Mapping[str, str]) -> None:
    """Add run keys to the settings in force: a service's ``env:`` exports to its job, as the host overlay did.

    Only run keys are taken. In a job (:func:`using`) the job's own mapping grows; with no job, the process default.
    """
    run = {str(k): str(v) for k, v in values.items() if is_run_key(str(k))}
    if not run:
        return
    current = _CURRENT.get()
    if isinstance(current, dict):
        current.update(run)
    else:
        install_default({**(_DEFAULT if current is None else current), **run})


@contextmanager
def using(values: Mapping[str, str] | None) -> Iterator[None]:
    """Run the block with these settings, replacing (not adding to) the default. ``None`` keeps the default."""
    if values is None:
        yield
        return
    token = _CURRENT.set({str(k): str(v) for k, v in values.items() if is_run_key(str(k))})
    try:
        yield
    finally:
        _CURRENT.reset(token)
