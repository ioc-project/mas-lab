#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The shape of one memory row: where a memory lives. Shared by ``bind.memory`` and the ``Memory`` infra kind."""

from __future__ import annotations

from typing import Any


def parse_memory_row(row: Any, field: str) -> dict[str, Any]:
    """``{url?, plugin?, secret?, params}`` from an address string or an object with a ``url`` and/or a ``plugin``, a
    ``secret`` and settings.

    The address names a scheme (``sqlite:``, ``acme://host/spaces/ID``) and carries no credential; a key is a
    SecretRef in ``secret``, never a value. ``plugin`` names the backend (its name or URN) instead of leaving the
    scheme to choose it; with a ``plugin`` the ``url`` is optional. Raises ``ValueError`` naming ``field``.
    """
    from mas.runtime.secrets.errors import SecretRefError
    from mas.runtime.secrets.ref import is_header_map_key, is_ref, is_secret_field
    from mas.runtime.secrets.url import check_url_has_no_credentials

    if isinstance(row, str):
        row = {"url": row}
    if not isinstance(row, dict):
        raise ValueError(f"{field} is an address or an object with a `url` or a `plugin`, got {row!r}")
    plugin = row.get("plugin")
    if plugin is not None and (not isinstance(plugin, str) or not plugin.strip()):
        raise ValueError(f"{field}.plugin is the name or URN of a memory plugin, got {plugin!r}")
    url = row.get("url")
    if url is None and plugin is None:
        raise ValueError(f"{field} is an address or an object with a `url` or a `plugin`, got {row!r}")
    if url is not None:
        if not isinstance(url, str) or not url.strip():
            raise ValueError(f"{field}.url is an address string, got {url!r}")
        if plugin is None and ":" not in url:
            raise ValueError(f"{field}.url {url!r} has no scheme (for example sqlite: or acme://host)")
        try:
            check_url_has_no_credentials(url, field=f"{field}.url")
        except SecretRefError as exc:
            raise ValueError(str(exc)) from None
    secret = row.get("secret")
    if secret is not None and not is_ref(secret):
        raise ValueError(f"{field}.secret is a SecretRef such as {{secret: NAME}}, never a value")
    params = {key: value for key, value in row.items() if key not in ("url", "plugin", "secret")}
    _no_literal_credential(params, field, is_ref, is_secret_field, is_header_map_key)
    return {
        **({"url": url.strip()} if url is not None else {}),
        **({"plugin": plugin.strip()} if plugin is not None else {}),
        **({"secret": secret} if secret is not None else {}),
        "params": params,
    }


def _no_literal_credential(value: Any, path: str, is_ref: Any, is_secret_field: Any, is_header_map_key: Any) -> None:
    """Refuse a credential written as a value, at any depth, in objects and lists: a secret field that is not a
    SecretRef, or a header that carries one (``Authorization``, ``X-Api-Key``, ...)."""
    from mas.runtime.secrets.ref import HTTP_SECRET_HEADERS

    if isinstance(value, list):
        for n, item in enumerate(value):
            _no_literal_credential(item, f"{path}[{n}]", is_ref, is_secret_field, is_header_map_key)
        return
    if not isinstance(value, dict):
        return
    for key, inner in value.items():
        where = f"{path}.{key}"
        if is_ref(inner):
            continue
        if is_secret_field(key):
            raise ValueError(f"{where} is a credential: put a SecretRef in `secret`, never a value here")
        if is_header_map_key(key):
            for header in inner if isinstance(inner, list) else [inner]:
                for name, val in header.items() if isinstance(header, dict) else ():
                    if str(name).lower() in HTTP_SECRET_HEADERS and not is_ref(val):
                        raise ValueError(f"{where}.{name} is a credential header: use a SecretRef, never a literal")
        _no_literal_credential(inner, where, is_ref, is_secret_field, is_header_map_key)
