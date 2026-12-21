#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Contract base classes.

The kinds of contract that exist, and what each guarantees, are listed by the
testkit catalogue (``testkit/catalog/contracts.yaml``).

Shipped ``CapabilityContract`` subclasses (importable from this package or
their modules) are ``ToolContract`` and ``MemoryContract``.  ``ContextContract``
is a ``BasePlugin``, not a ``CapabilityContract``.

Nearby protocols live in other modules (``ControlContract``,
``DelegationContract``, ``DesignPatternContract``, ``EngineContract``).
They are not subclasses of the types in this file.

Plugin dependency metadata
──────────────────────────
Every plugin declares its contract relationships via class variables::

    class MyPlugin(BasePlugin):
        plugin_id    = "my_plugin@v1"
        implements   = ["tool"]
        requires     = ["recorder"]
        governed_by  = ["budget"]
"""

import re as _re
from abc import ABC
from typing import Any, ClassVar, Dict, List, Optional

# ---------------------------------------------------------------------------
# @plugin decorator  (L3 — zero-ceremony plugin declaration)
# ---------------------------------------------------------------------------


def plugin(
    cls=None,
    *,
    plugin_id: Optional[str] = None,
    requires: Optional[List[str]] = None,
    governed_by: Optional[List[str]] = None,
):
    """Class decorator that auto-infers plugin metadata from the MRO.

    Removes the need for boilerplate ClassVars.  Usage::

        @plugin
        class MyTool(ToolContract):
            def get_name(self): return "my-tool"
            def execute(self, **kw): ...

        # Or with explicit overrides:
        @plugin(requires=["recorder"], governed_by=["budget"])
        class MyTool(ToolContract): ...

    What it infers:
    - ``plugin_id``: snake_case of class name + ``@v1`` (if not set)
    - ``implements``: walks MRO to find parent classes that have a
      non-None ``contract_id``; collects those IDs automatically
    """

    def _apply(cls):
        # --- plugin_id: auto-generate from class name if absent ---
        if not cls.__dict__.get("plugin_id"):
            name = cls.__name__
            # CamelCase → snake_case
            snake = _re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", name)
            snake = _re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", snake).lower()
            # Strip trailing _plugin / _tool suffixes for cleaner IDs
            for suffix in ("_plugin", "_tool"):
                if snake.endswith(suffix):
                    snake = snake[: -len(suffix)]
                    break
            cls.plugin_id = f"{snake}@v1"

        # --- implements: infer from contract hierarchy ---
        if not cls.__dict__.get("implements"):
            inferred = []
            for base in cls.__mro__:
                cid = base.__dict__.get("contract_id")
                if cid and cid not in inferred:
                    inferred.append(cid)
            if inferred:
                cls.implements = inferred

        # --- requires / governed_by: apply if given ---
        if requires is not None:
            cls.requires = requires
        if governed_by is not None:
            cls.governed_by = governed_by

        return cls

    if cls is not None:
        # Called as @plugin without arguments
        return _apply(cls)
    # Called as @plugin(...) with keyword arguments
    return _apply


class BasePlugin:
    """Plugin metadata and ``attach_agent``.

    Class variables (declare in subclasses):

    ``plugin_id`` : str
        Unique identifier, e.g. ``"my_tool@v1"``.

    ``implements`` : List[str]
        Contract IDs this plugin fulfills, e.g. ``["tool"]``.

    ``requires`` : List[str]
        Contract IDs this plugin needs injected, e.g. ``["recorder"]``.

    ``governed_by`` : List[str]
        Governance IDs applied to this plugin's operations,
        e.g. ``["budget"]``.
    """

    plugin_id: ClassVar[Optional[str]] = None
    implements: ClassVar[List[str]] = []
    requires: ClassVar[List[str]] = []
    governed_by: ClassVar[List[str]] = []

    def attach_agent(self, agent: Any) -> None:
        """Attach agent metadata (agent_id, config) to this plugin instance.

        Safe to override in subclasses.  Do NOT pull ``recorder``, ``registry``,
        or other capability objects here — declare them via ``requires`` instead
        and inject them through the plugin chain.
        """
        self.agent = agent
        self.config = getattr(agent, "config", {})
        self.agent_id = getattr(agent, "agent_id", "unknown")


# ---------------------------------------------------------------------------
# Policy exception
# ---------------------------------------------------------------------------


class PolicyViolation(Exception):
    """Raised by a governance plugin when a request violates policy.

    Attributes
    ----------
    contract_id : str
        The contract that raised the violation.
    reason : str
        Human-readable explanation.
    details : dict
        Machine-readable context for audit logging.
    """

    def __init__(
        self,
        contract_id: str,
        reason: str,
        details: Optional[Dict] = None,
    ) -> None:
        self.contract_id = contract_id
        self.reason = reason
        self.details = details or {}
        super().__init__(f"[{contract_id}] PolicyViolation: {reason}")


# ---------------------------------------------------------------------------
# CapabilityContract
# ---------------------------------------------------------------------------


class CapabilityContract(BasePlugin, ABC):
    """Base for contracts that define a CAPABILITY boundary.

    A ``BasePlugin`` (attach_agent, plugin metadata ClassVars) that names the
    contract it defines in ``contract_id``.  All capability contract classes
    should inherit from this rather than directly from ``BasePlugin``.

    A capability contract describes WHAT the agent can access.  Plugins
    implement it to expose a resource.  The agent consumes it through the
    interface methods.

    Characteristic properties:
    - Has input/output methods (``call_tool``, ``emit``, …)
    - Does NOT enforce policy — governance plugins do that

    Lifecycle hook involvement:
    - Methods fire pre_* / post_* hooks at their execution boundary
    - The runtime assembles hook chains from plugin registrations
    """

    contract_id: ClassVar[Optional[str]] = None
