#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a call layer says about itself. The composer reads these attributes directly."""

from __future__ import annotations

from typing import Any, ClassVar

from mas.runtime.layers.lifecycle import Lifecycle


class LayerBase(Lifecycle):
    """Base of every call layer plugin.

    A layer states where it sits with class attributes; an empty one means "use the library row, else the
    default". ``wrap(inner, params, *, call_kinds=)`` builds the layer over the next call.
    """

    #: ``all`` (one shared copy for the engine) or ``destination`` (one per leaf). Empty: from the library row.
    per: ClassVar[str] = ""
    #: Call kinds the layer applies to by default (``llm``, ``tool``, ``send``). Empty: from the library row.
    call_kinds: ClassVar[tuple[str, ...]] = ()
    #: Higher wraps outside. ``None``: from the library row, else 0.
    priority: ClassVar[int | None] = None
    #: The priority of a ``per: all`` copy of the layer that sets none of its own. ``None``: the same as ``priority``.
    shared_priority: ClassVar[int | None] = None
    #: Layers (by name) that a ``per: all`` copy of this layer must wrap, whatever priority it is given: a pipeline that
    #: puts it under one of them refuses to build and says why.
    shared_above: ClassVar[tuple[str, ...]] = ()
    #: Capability names this layer gives to the layers above it. Any name; a layer's ``requires_below`` asks for it.
    provides: ClassVar[tuple[str, ...]] = ()
    #: Capabilities a layer below this one must provide. A pipeline where none does refuses to build, and says which.
    requires_below: ClassVar[tuple[str, ...]] = ()
    #: Capabilities that make this layer work better when a layer below provides them. Never refuses; shown as advice.
    recommends_below: ClassVar[tuple[str, ...]] = ()
    #: One line: why the layer needs or recommends what it lists. Strict needs must give it.
    why: ClassVar[str] = ""
    stores_llm_responses: ClassVar[bool] = False
    paces_llm_calls: ClassVar[bool] = False
    #: The layer reacts to the inner call raising (retry, circuit breaker); not for the shared ``per: all`` copy.
    observes_failures: ClassVar[bool] = False
    #: The layer may answer a call without sending it on (a breaker that is open, a ceiling reached). ``False``
    #: declares that every call it handles reaches the next call; the conformance kit then checks that, and does not
    #: look for a refusal.
    refuses: ClassVar[bool] = True
    #: For a layer that refuses: how to put it in a state where it refuses the next call, as the conformance kit
    #: drives it. ``params`` are what ``wrap`` is given, ``failures`` the failing calls to make first (a breaker opens
    #: after them; default 0) and ``ops`` the operations it then refuses (``LLM_CALL``, ``TOOL_CALL``).
    refusal: ClassVar[dict[str, Any] | None] = None
    #: The layer keeps state between calls. ``False`` declares it keeps none (the kit checks it holds no spec port);
    #: otherwise the kit checks what it keeps survives a checkpoint restore.
    keeps_state: ClassVar[bool] = True
    #: The layer sends a call whose route failed on to the next route of its name (the kit checks it does so safely).
    falls_back: ClassVar[bool] = False

    @classmethod
    def wrap(
        cls,
        inner: Any,
        params: dict[str, Any] | None = None,
        *,
        call_kinds: tuple[str, ...] | None = None,
    ) -> Any:
        raise NotImplementedError(f"{cls.__name__} must implement wrap(inner, params, *, call_kinds=)")
