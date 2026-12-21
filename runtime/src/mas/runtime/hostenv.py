#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The environment a host hands to library and runtime code.

Library and runtime code never touches ``os.environ``. The CLI entry points call :func:`install`
once (:func:`mas.runtime.entrypoint.install_host_environment`); code here reads :func:`get`.
It is one dictionary per process, fixed at start: what changes a run (a model, a cache, a pacing rate) is a job
setting, not a host value (:mod:`mas.runtime.settings`).

Only declared keys are readable: the ``MAS_*`` configuration namespace (but not ``MAS_SECRET_*``) and
:data:`mas.runtime.envkeys.DECLARED_KEYS`. Every other host variable, an API key among them, is dropped.
The env secret store's ``MAS_SECRET_*`` variables and the installer's index URLs (which may carry a
token) are kept apart, behind :func:`private` (ctl only).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from mas.runtime.envkeys import CREDENTIAL_FREE_URLS, DECLARED_KEYS, declared_process_keep
from mas.runtime.secrets.errors import SecretRefError
from mas.runtime.secrets.url import check_url_has_no_credentials

SECRET_PREFIX = "MAS_SECRET_"
# The credential variables the code base knows, and the secret each one becomes (``mas-ctl secrets migrate``).
KNOWN_ENV_NAMES = MappingProxyType(
    {
        "OPENAI_API_KEY": "openai",
        "ANTHROPIC_API_KEY": "anthropic",
        "GEMINI_API_KEY": "gemini",
        "AZURE_OPENAI_API_KEY": "azure",
        "AWS_BEARER_TOKEN_BEDROCK": "bedrock",
        "VERTEX_ACCESS_TOKEN": "vertex",
        "GROQ_API_KEY": "groq",
        "OPENROUTER_API_KEY": "openrouter",
        "XAI_API_KEY": "xai",
        "LITELLM_API_KEY": "litellm",
        "CEREBRAS_API_KEY": "cerebras",
        "MISTRAL_API_KEY": "mistral",
        "VLLM_API_KEY": "vllm",
        "HF_TOKEN": "hf",
        "DATABRICKS_TOKEN": "databricks",
        "OPENRESPONSES_API_KEY": "openresponses",
        "NEO4J_PASSWORD": "neo4j",
        "CLICKHOUSE_PASSWORD": "clickhouse",
    }
)

PRIVATE_KEYS = frozenset(
    {"UV_INDEX", "UV_DEFAULT_INDEX", "UV_INDEX_URL", "UV_EXTRA_INDEX_URL", "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL"}
)


def declared(name: str) -> bool:
    """True for a key library code may read."""
    return not name.startswith(SECRET_PREFIX) and (
        name in DECLARED_KEYS or name in declared_process_keep() or name.startswith("MAS_")
    )


def _is_private(name: str) -> bool:
    return name.startswith(SECRET_PREFIX) or name in PRIVATE_KEYS


def is_credential_name(name: str) -> bool:
    """A provider key the env secret import knows (``OPENAI_API_KEY``, ...), ``MAS_SECRET_*`` or an index URL."""
    return name in KNOWN_ENV_NAMES or _is_private(name)


class HostEnvironmentError(RuntimeError):
    """The host environment holds a value this process refuses to hand to its children."""


def refuse_credentialed_urls(env: Mapping[str, str]) -> None:
    """Raise when a proxy, OTLP endpoint or store address (:data:`~mas.runtime.envkeys.CREDENTIAL_FREE_URLS`)
    holds a user, a password or a credential query parameter, or does not parse."""
    for name in sorted(CREDENTIAL_FREE_URLS):
        raw = str(env.get(name) or "").strip()
        # A value with no ``://`` is read both as written (``http:/u:p@h``) and as a bare authority.
        try:
            for candidate in (raw,) if "://" in raw else (raw, f"//{raw}") if raw else ():
                check_url_has_no_credentials(candidate, field=name)
        except SecretRefError as exc:
            raise HostEnvironmentError(
                f"{exc} MAS Lab hands {name} to its processes, so it must not hold a secret: point it at a "
                "proxy, collector or store that needs no credentials in the URL (for OTLP, put the token in "
                "the otel plugin's headers as a secret ref)."
            ) from None


_HOST: Mapping[str, str] = {}
_INSTALLED = False


def install(env: Mapping[str, str] | None) -> None:
    """Install the host's environment. A dict is copied without its undeclared keys; another mapping (the
    test harness's ``os.environ``) is read through, filtered at every read."""
    global _HOST, _INSTALLED
    if env is None or isinstance(env, dict):
        _HOST = {k: v for k, v in (env or {}).items() if declared(k) or _is_private(k)}
    else:
        _HOST = env
    _INSTALLED = True


def add(values: Mapping[str, str]) -> None:
    """Add declared values to the installed host, once at start (a daemon told its workspace on its command line)."""
    global _HOST
    _HOST = {**dict(_HOST), **{k: str(v) for k, v in values.items() if declared(k) or _is_private(k)}}


def installed() -> bool:
    """True once a host (an entry point, a spawn worker, the test harness) has installed its environment."""
    return _INSTALLED


def get(name: str, default: str | None = None) -> str | None:
    value = _HOST.get(name) if declared(name) else None
    return default if value is None else value


def private(name: str) -> str | None:
    """A ``MAS_SECRET_*`` variable or an installer index URL. Ctl only: the env store and ``plugin install``."""
    if not _is_private(name):
        raise KeyError(f"{name} is not a private host key")
    return _HOST.get(name)


def snapshot() -> dict[str, str]:
    """The declared host environment, for a child process's allowlist."""
    return {k: v for k, v in list(_HOST.items()) if declared(k)}
