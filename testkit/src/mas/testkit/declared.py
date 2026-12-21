#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A shipped plugin declares the optional features its class has.

The kit asks a plugin only what it declares (an invariant about a feature it does not declare is outside its contract),
so a plugin that has a feature and does not declare it is never asked about it. The reference plugins show an invariant
can run; this shows the plugins in use are not escaping it. It decides from the class alone, for the cases a class gives
away, and invents none:

* **identity scheme**: it subclasses an optional interface (``Verifier``, ``Describer``, ``Handshaker``, ``Revoker``,
  ``Delegator``, ``Issuer``) if and only if it lists the matching capability (``docs/references/identity.md``: "declared
  by subclassing it and by listing its name in ``capabilities``");
* **retrier**: it does not keep a ``max_attempts`` or a ``backoff_s`` it does not list in ``PARAMS``;
* **executor**: it does not keep a ``timeout_s`` (or ``timeout``) on its instances without a ``timeout_s`` on its class,
  which is where the kit reads it.

:func:`problems` lists each case, with the plugin; ``tests/test_declared_features.py`` fails on one.
"""

from __future__ import annotations

from typing import Any

from mas.testkit import certify

__all__ = ["problems", "problems_of"]


def _identity(cls: type) -> list[str]:
    from mas.library.standard.lib.identity import contract as c

    pairs = (
        ("verify", c.Verifier),
        ("describe", c.Describer),
        ("handshake", c.Handshaker),
        ("revoke", c.Revoker),
        ("delegate", c.Delegator),
        ("issue", c.Issuer),
    )
    caps = set(getattr(cls, "capabilities", ()))
    out = []
    for cap, iface in pairs:
        has = iface in cls.__mro__
        if has and cap not in caps:
            out.append(f"subclasses {iface.__name__} and does not list {cap!r} in capabilities")
        if cap in caps and not has:
            out.append(f"lists {cap!r} in capabilities and does not subclass {iface.__name__}")
    return out


def _retrier(cls: type) -> list[str]:
    try:
        made: Any = cls()
    except TypeError:
        return []  # it needs settings the kit gives it: nothing is read from the class alone
    listed = set(getattr(cls, "PARAMS", ()))
    return [
        f"keeps {name} and does not list it in PARAMS"
        for name in ("max_attempts", "backoff_s")
        if hasattr(made, name) and name not in listed
    ]


def _executor(cls: type) -> list[str]:
    try:
        made: Any = cls()
    except TypeError:
        return []
    kept = [n for n in ("timeout_s", "timeout") if hasattr(made, n)]
    return [
        f"keeps {n} on its instances and has no timeout_s on its class" for n in kept if not hasattr(cls, "timeout_s")
    ]


CHECKS = {"identity_scheme": _identity, "retrier": _retrier, "executor": _executor}


def problems_of(kind: str, cls: type) -> list[str]:
    """What ``cls``, a plugin of ``kind``, has and does not declare; empty for a kind this does not decide."""
    check = CHECKS.get(kind)
    return check(cls) if check else []


def problems() -> list[str]:
    """Every shipped (registered, not a reference) plugin of a kind this decides, with what it does not declare."""
    out: list[str] = []
    for kind in CHECKS:
        for name in certify.registered(kind):
            if ":" in name:
                continue  # a reference plugin of the kit
            cls, _ = certify.kind(kind).load(name)  # type: ignore[union-attr]
            out += [f"{kind} {name}: {p}" for p in problems_of(kind, cls)]
    return out
