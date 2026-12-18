#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""ObservabilityPlugin — read-only base for all telemetry export plugins."""

from __future__ import annotations

import json
import logging
from typing import Any, ClassVar

from mas.runtime.boundary.obs.transition import TransitionEvent
from mas.runtime.contracts.base import CapabilityContract

_logger = logging.getLogger(__name__)


class ObservabilityPlugin(CapabilityContract):
    """Subscribe to contract transitions in **read mode** (never blocks execution).

    Export plugins inherit from this class.
    The kernel notifies subscribers on every boundary append via
    ``ObservabilityOperator``.
    """

    contract_id = "observability"
    mode: ClassVar[str] = "read"

    FILTERS_BY_CATEGORY: ClassVar[bool] = False
    """It takes ``categories_include`` and ``categories_exclude`` and writes only the categories they leave in."""

    USES: ClassVar[frozenset[str]] = frozenset()
    """The APIs it uses: ``export.emit`` for a span or log exporter that sends what it saw to a collector."""

    def on_transition(self, event: TransitionEvent) -> None:
        """Handle one Mealy boundary transition. Override in subclasses."""

    def on_record(self, record: dict[str, Any]) -> None:
        """Handle one record that is not a kernel transition (published by a library with ``publish_record``).

        Every observability plugin gets every record, so the default hands it to :meth:`write_record`: a plugin
        needs no knowledge of what a library adds. Override for a specific treatment of a kind of record, and call
        ``super().on_record(record)`` to keep the default dump too.
        """
        self.write_record(record)

    def write_record(self, record: dict[str, Any]) -> None:
        """The default dump of a record: one structured JSON line on this module's logger.

        An exporter overrides this with its own serialization (a file line, a span, a log record).
        """
        _logger.info("%s", json.dumps(record, sort_keys=True, default=str))

    def flush(self) -> None:
        """Flush buffered export output (override in plugins that buffer)."""

    def close(self) -> None:
        """Release export resources after a run (defaults to flush)."""
        self.flush()

    def attach_agent(self, agent: object) -> None:
        super().attach_agent(agent)
        self._agent_id = getattr(agent, "agent_id", self.agent_id)
