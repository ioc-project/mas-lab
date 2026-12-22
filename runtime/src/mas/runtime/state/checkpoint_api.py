#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The one path from the host to a checkpoint store: through the APIs the store declared.

A store declares ``state.save`` (it takes a snapshot to keep) and ``state.restore`` (it gives one back) in ``USES``. The
host never calls ``store.save`` or ``store.load_payload`` itself: it calls :func:`save` and :func:`restore`, which go
through a door built once per store from that declaration. A store that did not declare the API is refused (a read-only
store takes no save), with a typed :class:`~mas.runtime.contracts.apis.ApiNotDeclared` and one ``api_refused`` event,
and the store is never reached.
"""

from __future__ import annotations

import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mas.runtime.contracts.apis import Api, build_api, declared_uses

_APIS: dict[int, tuple[weakref.ref[Any], Api]] = {}


def store_doors(store: Any) -> dict[str, Callable[..., Any]]:
    """The store's own function behind each state API (what the kit checks the gate against)."""
    return {
        "state.save": lambda payload, **kw: store.save(payload, **kw),
        "state.restore": lambda path: store.load_payload(path),
    }


def store_api(store: Any) -> Api:
    """The state API handed to ``store``: built once from what its class declared, then looked up."""
    held = _APIS.get(id(store))
    if held is not None and held[0]() is store:
        return held[1]
    api = build_api(
        "checkpoint_store",
        str(type(store).__name__),
        declared_uses(type(store), "checkpoint_store"),
        store_doors(store),
    )
    key = id(store)
    try:
        _APIS[key] = (weakref.ref(store, lambda _r, key=key, apis=_APIS: apis.pop(key, None)), api)
    except TypeError:  # an object that cannot be weakly referenced is not remembered: its API is built on each call
        pass
    return api


def save(store: Any, payload: dict[str, Any], *, label: str = "") -> Path:
    """Write ``payload`` through the store's ``state.save`` door; returns the path it was saved at."""
    door = store_api(store).state.save
    return door(payload, label=label) if label else door(payload)


def restore(store: Any, path: Path | str) -> dict[str, Any]:
    """Read the checkpoint at ``path`` through the store's ``state.restore`` door."""
    return store_api(store).state.restore(Path(path))
