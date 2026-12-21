#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Memory and CPU sanity limits as a governance plugin: stop the run at the cap, with a typed reason."""

from __future__ import annotations

import threading
import weakref

from mas.library.standard.lib.limits import number_limit
from mas.library.standard.lib.resources.probe import max_rss_mb, total_cpu_s
from mas.runtime import hostenv
from mas.runtime.contracts.governance import EgressIntentView
from mas.runtime.contracts.resource_probe import new_resource_probe
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision

PLUGIN_ID = "resource_limit"
REASON_RSS = "resource-limit:rss"
REASON_CPU = "resource-limit:cpu"

# The names the skill script sandbox reads (mirrors ``sandbox.runner``; this library does not import it).
_TOOL_CPU_ENV = "MAS_TOOL_CPU_LIMIT_S"
_TOOL_MEMORY_ENV = "MAS_TOOL_MEMORY_LIMIT_MB"


def _limit(name: str, raw: object) -> float | None:
    return number_limit("resource_limit", name, raw, allow_zero=False)


# The tool limits exported by the plugins that are alive: the overlay is process-wide, so what a plugin exports must
# end with it, and with several alive the lowest value of each name wins (a limit is only ever lowered).
_EXPORTS: dict[int, dict[str, str]] = {}
_EXPORTED_NAMES = (_TOOL_CPU_ENV, _TOOL_MEMORY_ENV)
_EXPORT_LOCK = threading.Lock()


def _publish() -> None:
    """Make the overlay hold the lowest value each live plugin exported, and nothing for a name none exports."""
    with _EXPORT_LOCK:
        wanted = {
            name: str(min(float(v[name]) for v in _EXPORTS.values() if name in v))
            for name in _EXPORTED_NAMES
            if any(name in v for v in _EXPORTS.values())
        }
        hostenv.clear_overlay([n for n in _EXPORTED_NAMES if n not in wanted])
        if wanted:
            hostenv.set_overlay(wanted)


def _release(key: int) -> None:
    _EXPORTS.pop(key, None)
    _publish()


class ResourceLimitPlugin:
    """Stop a run whose process has used more memory or CPU time than the spec allows.

    The check is made when the run is about to make an LLM call or a tool call, from what the operating system
    reports (a ``resource_probe`` plugin); a limit left unset is not checked. A run that exceeds a limit
    ends with ``TERMINATE`` and a reason that starts with ``resource-limit:rss`` or ``resource-limit:cpu``. The
    check is between calls, so a single long call can go past the limit before it is noticed.

    * ``max_rss_mb``: peak memory of the lab process, or of any child process it started, in MB. A peak does not
      go down: a process that runs several runs counts the largest.
    * ``max_cpu_s``: CPU seconds (user plus system) used by the lab process and its ended children since this
      plugin was created.
    * ``tool_max_cpu_s``, ``tool_max_memory_mb``: limits for the subprocess of a skill script (the sandbox of the
      skills library applies them with ``setrlimit`` before the script starts: CPU time, and address space). They
      can lower the sandbox's fixed limits (60 s, 512 MB), never raise them. They are process-wide while exported.
      Memory is enforced where the OS enforces address-space limits (Linux); macOS accepts the call and does not
      enforce it.
      The limits are exported while the plugin lives and withdrawn by ``close()`` or when it is collected; with
      several plugins alive the lowest value of each applies.
    """

    plugin_id = "resource_limit@v1"
    # The settings that limit a quantity measured by the operating system (memory, CPU time): the testkit puts the
    # quantity over each and checks the plugin refuses.
    MEASURED_LIMITS = ("max_rss_mb", "max_cpu_s")

    def __init__(
        self,
        max_rss_mb: float | None = None,
        max_cpu_s: float | None = None,
        tool_max_cpu_s: float | None = None,
        tool_max_memory_mb: float | None = None,
    ) -> None:
        self.max_rss_mb = _limit("max_rss_mb", max_rss_mb)
        self.max_cpu_s = _limit("max_cpu_s", max_cpu_s)
        self.tool_max_cpu_s = _limit("tool_max_cpu_s", tool_max_cpu_s)
        self.tool_max_memory_mb = _limit("tool_max_memory_mb", tool_max_memory_mb)
        self._probe = new_resource_probe()
        self._cpu_start = total_cpu_s(self._probe.usage())
        exported = {}
        if self.tool_max_cpu_s is not None:
            exported[_TOOL_CPU_ENV] = str(self.tool_max_cpu_s)
        if self.tool_max_memory_mb is not None:
            exported[_TOOL_MEMORY_ENV] = str(self.tool_max_memory_mb)
        self._key = id(self)
        if exported:
            _EXPORTS[self._key] = exported
            _publish()
        # the limits end with the plugin: closed, or collected with its session
        self._finalizer = weakref.finalize(self, _release, self._key)

    def close(self) -> None:
        """Withdraw this plugin's tool limits; those of another live plugin stay."""
        self._finalizer()

    def refusal(self) -> tuple[str, str] | None:
        """``(typed reason, text)`` when a limit is exceeded, else ``None``."""
        if self.max_rss_mb is None and self.max_cpu_s is None:
            return None
        snap = self._probe.usage()
        if not snap:
            return None  # the OS gives no numbers here: the limit cannot be checked
        if self.max_rss_mb is not None:
            peak = max_rss_mb(snap)
            if peak > self.max_rss_mb:
                return REASON_RSS, f"{REASON_RSS}: peak memory {peak:.0f} MB is over max_rss_mb {self.max_rss_mb:g}"
        if self.max_cpu_s is not None:
            used = total_cpu_s(snap) - self._cpu_start
            if used > self.max_cpu_s:
                return REASON_CPU, f"{REASON_CPU}: CPU time {used:.1f} s is over max_cpu_s {self.max_cpu_s:g}"
        return None

    def evaluate_egress(self, intent: EgressIntentView, *, config: KernelConfig):
        if intent.op not in {"LLM_CALL", "TOOL_CALL"}:
            return GovDecision.ALLOW, PLUGIN_ID, "not an LLM or tool call"
        over = self.refusal()
        if over is not None:
            return GovDecision.TERMINATE, PLUGIN_ID, over[1]
        return GovDecision.ALLOW, PLUGIN_ID, "memory and CPU time within limits"
