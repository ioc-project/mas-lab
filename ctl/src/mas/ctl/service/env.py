#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The environment of a service child, and what a service exports to the run.

A declared ``env:`` map for a child process: plain strings, or SecretRefs revealed at spawn.

A service, a fixture or a shell step names the variables its own child gets. A value is a
plain string or ``{secret: NAME}``. A SecretRef is revealed only into that child's environment
when it starts; it never enters hostenv, a log line, or another process.

A plain value is refused where it would carry a secret: under a provider key name the env
secret import knows (``OPENAI_API_KEY``, ...) or a ``MAS_SECRET_*`` name, and a URL with
credentials in it (``http://user:password@proxy``). Those take ``{secret: NAME}``. So is a plain
installer index URL (``PIP_INDEX_URL``, ``UV_INDEX``, ...), which may carry a token, and a proxy,
OTLP endpoint or store address with a user in it (``HTTPS_PROXY: user@proxy:3128``).
"""

from __future__ import annotations

import threading
from collections.abc import Hashable, Mapping
from typing import Any, Union

from mas.ctl.service.spec import ServiceSpec
from mas.runtime import hostenv
from mas.runtime.envkeys import BASE_KEYS, CHILD_KEYS
from mas.runtime.secrets import SecretRef, SecretRefError, child_env, prepare_manifest
from mas.runtime.secrets.resolver import reveal_mapping

DeclaredEnv = dict[str, Union[str, SecretRef]]


def compile_env(raw: Any, *, where: str) -> DeclaredEnv:
    """Validate a declared ``env`` map. ``env:`` strings, removed ``*_env`` keys and literal secrets are refused."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError(f"{where}.env must be a mapping of name to value")
    hydrated = prepare_manifest(dict(raw), source=f"{where}.env")
    out: DeclaredEnv = {}
    for key, value in hydrated.items():
        name = str(key)
        if isinstance(value, SecretRef):
            out[name] = value
            continue
        if not isinstance(value, (str, int, float, bool)):
            raise ValueError(f"{where}.env.{name}: expected a string or {{secret: NAME}}, got {type(value).__name__}")
        if hostenv.is_credential_name(name):
            raise SecretRefError(f"{where}.env.{name}: holds a credential; write {{secret: NAME}}, not a value")
        try:
            hostenv.refuse_credentialed_urls({name: str(value)})
        except hostenv.HostEnvironmentError:
            raise SecretRefError(
                f"{where}.env.{name}: a proxy, OTLP endpoint or store address may not hold credentials; "
                "point it at one that needs none in the URL"
            ) from None
        out[name] = str(value)
    return out


def plain_env(env: Mapping[str, Any]) -> dict[str, str]:
    """Only the non-secret entries: what may be exported to the run or written in a log."""
    return {key: value for key, value in env.items() if isinstance(value, str)}


def build_env(
    spec: ServiceSpec, base_env: Mapping[str, str] | None, inherit: Mapping[str, str] | None = None
) -> dict[str, str]:
    """The child's environment: the allowlisted part of *base_env*, *inherit*, then the declared ``env``.

    *base_env* is what the caller lets a child see (the CLI's ``child_env(lab=True)``); ``None`` means the
    host's ``child_env()``. ``env_mode: minimal`` keeps only what a program needs to run at all, no trust
    anchor or proxy. A SecretRef is revealed here and only here: into this child, never a log or the run.
    """
    base = child_env() if base_env is None else base_env
    keys = BASE_KEYS if spec.env_mode == "minimal" else CHILD_KEYS
    env = {name: value for name, value in base.items() if name in keys or name in spec.passthrough}
    env.update(inherit or {})
    env.update(reveal_mapping(spec.env))
    return env


# name -> (value, holders): one process may run several benchmarks (the controller daemon), so what a
# service exports to the run (the hostenv overlay) is shared and counted.
_EXPORTED: dict[str, tuple[str, int]] = {}
_HOLDERS: dict[Hashable, tuple[str, ...]] = {}
_EXPORT_LOCK = threading.Lock()


def export_env(owner: Hashable, values: Mapping[str, str], *, label: str = "") -> None:
    """Export *values* to the run (the hostenv overlay) for *owner*. A SecretRef is never among them.

    The whole map is checked before anything is exported, so a refused map changes nothing; a value that
    differs from one a running service of another benchmark exported is an error. Idempotent per owner.
    """
    with _EXPORT_LOCK:
        if owner in _HOLDERS:
            return
        for key, value in values.items():
            current = _EXPORTED.get(key)
            if current is not None and current[0] != value:
                raise RuntimeError(
                    f"service {label!r}: env {key} conflicts with the value "
                    "exported by a service of another running benchmark"
                )
        hostenv.set_overlay({k: v for k, v in values.items() if k not in _EXPORTED})
        for key, value in values.items():
            held = _EXPORTED.get(key)
            _EXPORTED[key] = (held[0], held[1] + 1) if held else (value, 1)
        _HOLDERS[owner] = tuple(values)


def release_env(owner: Hashable) -> None:
    """Release *owner*'s exports; the last holder of a name takes it out of the overlay."""
    with _EXPORT_LOCK:
        for key in _HOLDERS.pop(owner, ()):
            value, count = _EXPORTED[key]
            if count > 1:
                _EXPORTED[key] = (value, count - 1)
                continue
            del _EXPORTED[key]
            hostenv.clear_overlay([key])


def exported_env() -> dict[str, str]:
    with _EXPORT_LOCK:
        return {key: value for key, (value, _count) in _EXPORTED.items()}
