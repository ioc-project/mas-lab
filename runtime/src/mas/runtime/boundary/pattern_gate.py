#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The host's door for a design pattern: what a pattern may ask of the host, checked where the kernel takes it.

A design pattern never calls the model, a tool or the operator: it returns symbols (a model call, a tool call, a
context request) and the kernel turns them into effects. So the door is the kernel's own step: each symbol a pattern
returned is taken through the pattern's API (``model.call`` for a model call, ``tools.call`` for a tool call), and a
steer that arrives for it is taken through ``steer.interrupt`` (from idle) or ``steer.redirect`` (in the middle of a
turn). A symbol the pattern did not declare is refused with the typed, value-free error and one ``api_refused``
event, and the step is undone as a failed pattern step is: the refusal never reaches the state machine.

The gate is resolved once, when the kernel gets its pattern; a declared API is the host's function itself."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import Any

from mas.runtime.boundary.apis import Api, ApiNotDeclared, build_api, declared_uses, expand
from mas.runtime.schema.egress import EgressSymbol, InvokeEngineIo

logger = logging.getLogger(__name__)

KIND = "design_pattern"
_ASKS = ("model.call", "tools.call", "steer.interrupt", "steer.redirect")
_WARNED: set[type] = set()


def _pass() -> None:
    """The host's side of an API the kernel takes: nothing to run, the kernel acts on the symbol afterwards."""
    return None


#: The host's function behind each API a pattern can ask (the kernel acts on the symbol after the check).
DOORS: dict[str, Callable[..., Any]] = {name: _pass for name in _ASKS}


_DECLARED: dict[type, frozenset[str]] = {}


def pattern_declared(cls: type) -> frozenset[str]:
    """What :func:`_declared` says, read once for a class."""
    found = _DECLARED.get(cls)
    if found is None:
        found = _DECLARED[cls] = _declared(cls)
    return found


def _declared(cls: type) -> frozenset[str]:
    """The APIs a pattern class declares: its ``USES`` and flags; a class with no ``USES`` is a pattern written
    before them, read for one release as one that asks the model and takes the steers its ``STEER_MODES`` names."""
    try:
        uses = declared_uses(cls, KIND)
    except ValueError:
        if "USES" in vars(cls):
            raise
        # A subclass sets a flag (ARMS_TIMERS, SENDS_TOOL_CALLS) over the USES it inherits: it declares both.
        own = declared_uses(type(cls.__name__, (cls,), {"USES": frozenset()}), KIND)
        uses = own | expand(cls.USES)
    if hasattr(cls, "USES"):
        return uses
    legacy = {"model.call"}
    if {"preempt", "replace"} & set(getattr(cls, "STEER_MODES", ())):
        legacy |= {"steer.interrupt", "steer.redirect"}
    if cls not in _WARNED:
        _WARNED.add(cls)
        logger.warning(
            "%s declares no USES: it is read as asking the model%s; add USES = frozenset({...}); "
            "this stops in the next release",
            cls.__name__,
            " and taking steers" if len(legacy) > 1 else "",
        )
    return uses | frozenset(legacy)


class PatternGate:
    """One pattern's API, and the checks the kernel makes with it.

    What a pattern declared is read once. The API object (the refusers and their ``api_refused`` events) is built the
    first time something is refused, or asked for (``api``): a gate whose pattern keeps to its declaration builds none.
    """

    def __init__(
        self,
        plugin: Any,
        *,
        context: dict[str, Any] | None = None,
        probe: Callable[[], Any] | None = None,
        emit: Callable[[dict[str, Any]], None] | None = None,
        debug_on: bool | None = None,
    ) -> None:
        self.plugin = plugin
        self.declared = pattern_declared(type(plugin))
        self._wiring = {"context": context, "probe": probe, "emit": emit, "debug_on": debug_on}
        self._api: Api | None = None

    @property
    def api(self) -> Api:
        if self._api is None:
            plugin = self.plugin
            name = str(getattr(plugin, "plugin_id", "") or type(plugin).__name__)
            self._api = build_api(KIND, name, self.declared, DOORS, **self._wiring)
        return self._api

    def refused_symbol(self, egress: Iterable[EgressSymbol]) -> ApiNotDeclared | None:
        """The refusal for the first symbol the pattern returned and did not declare, or ``None``."""
        declared = self.declared
        try:
            for symbol in egress:
                if type(symbol) is InvokeEngineIo:
                    if symbol.op == "LLM_CALL":
                        if "model.call" not in declared:
                            self.api.model.call()
                    elif symbol.op == "TOOL_CALL" and "tools.call" not in declared:
                        self.api.tools.call()
        except ApiNotDeclared as exc:
            return exc
        return None

    def refused_steer(self, *, idle: bool) -> ApiNotDeclared | None:
        """The refusal for a steer the pattern did not declare it takes, or ``None``."""
        name = "steer.interrupt" if idle else "steer.redirect"
        if name in self.declared:
            return None
        try:
            (self.api.steer.interrupt if idle else self.api.steer.redirect)()
        except ApiNotDeclared as exc:
            return exc
        return None
