#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Shared live-LLM slot scheduler (token bucket + in-flight cap).

Sits *after* routing and *after* ``llm_cache``: cache hits never acquire a
slot. Every pacing middleware and every judge call on a machine shares one
file-backed store, so multiprocess and multithreaded evaluations do not flood
the provider. The ``llm_scheduler`` infra middleware wraps it; the runtime has
no part in it.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterator, Mapping

from mas.runtime.driver.executors import clock
from mas.runtime.reliability.tables import Run

try:
    import fcntl
except ImportError:  # pragma: no cover - non-Unix
    fcntl = None  # type: ignore[assignment]

_LOCK = threading.Lock()
_POLICY: "SchedulerPolicy | None" = None

_VALID_KEYS = frozenset({"provider", "model", "user"})

# The environment variables a host may read for the scheduler, and the override each one sets. The host
# (``mas-ctl``, ``mas-lab``) reads them once; this module never reads the environment. Each value is not a
# secret, so a host may forward the names to a child (see ``mas.runtime.envkeys.declare_lab_keys``).
ENV_OVERRIDES: dict[str, tuple[str, type]] = {
    "MAS_LLM_RPM": ("requests_per_minute", float),
    "MAS_LLM_MAX_IN_FLIGHT": ("max_in_flight", int),
    "MAS_LLM_SCHEDULER_USER": ("user", str),
    "MAS_LLM_SCHEDULER_PROVIDER": ("provider", str),
    "MAS_LLM_SCHEDULER_MODEL": ("model", str),
    "MAS_LLM_SCHEDULER_STATE": ("state_path", str),
}
ENV_KEYS = frozenset(ENV_OVERRIDES)

# Explicit overrides a host (``mas-ctl``, ``mas-lab``) installs for this process.
# The runtime never reads the environment: the CLI reads its variables once and
# hands the values over here. Keys: ``requests_per_minute``, ``max_in_flight``,
# ``user``, ``provider``, ``model``, ``state_path``. A key set here wins over
# the step's ``params``.
_OVERRIDES: dict[str, Any] = {}
_OVERRIDE_KEYS = frozenset({"requests_per_minute", "max_in_flight", "user", "provider", "model", "state_path"})


def install_overrides(overrides: Mapping[str, Any] | None) -> None:
    """Replace the process-wide scheduler overrides (``None`` clears them)."""
    unknown = set(overrides or {}) - _OVERRIDE_KEYS
    if unknown:
        raise ValueError(f"unknown llm_scheduler override(s): {sorted(unknown)}")
    _OVERRIDES.clear()
    _OVERRIDES.update({k: v for k, v in (overrides or {}).items() if v not in (None, "")})


_DEFAULT_USER: ContextVar[str] = ContextVar("mas_llm_scheduler_default_user", default="")


def _effective_overrides() -> dict[str, Any]:
    out = dict(_OVERRIDES)
    if not out.get("user") and _DEFAULT_USER.get():
        out["user"] = _DEFAULT_USER.get()
    return out


def current_overrides() -> dict[str, Any]:
    """What a spawned worker needs to reproduce: the installed overrides plus this run's default user."""
    return _effective_overrides()


def explicit_overrides() -> dict[str, Any]:
    """Only what a host installed (no run default), for save and restore."""
    return dict(_OVERRIDES)


@contextmanager
def default_user(user: str) -> Iterator[None]:
    """Fairness key for one run (this context) unless the host already overrode ``user``.

    Scoped to the block and to the calling context, not the process: the next experiment in a
    long-lived controller does not inherit this one's name.
    """
    token = _DEFAULT_USER.set(user or "")
    try:
        yield
    finally:
        _DEFAULT_USER.reset(token)


def resolve_state_path(path: str | Path | None = None) -> Path:
    if path:
        return Path(path).expanduser().resolve()
    override = _OVERRIDES.get("state_path")
    if override:
        return Path(str(override)).expanduser().resolve()
    from mas.runtime.xdg import mas_cache_root

    return (mas_cache_root() / "llm_scheduler.json").resolve()


@dataclass(frozen=True)
class SchedulerPolicy:
    max_in_flight: int = 8
    requests_per_minute: float = 0.0
    keys: tuple[str, ...] = ("provider", "model")
    user: str = "default"
    provider: str = ""
    state_path: Path | None = None
    timeout_s: float | None = None  # seconds a call may wait for a slot; None waits as long as it takes
    burst: float = 0.0  # token-bucket size in calls; 0 = a minute of calls (or max_in_flight, if larger)

    @classmethod
    def from_params(cls, params: dict[str, Any] | None = None) -> "SchedulerPolicy":
        params = dict(params or {})
        raw_keys = params.get("keys") or ("provider", "model")
        if isinstance(raw_keys, str):
            raw_keys = [part.strip() for part in raw_keys.split(",") if part.strip()]
        keys = tuple(k for k in raw_keys if k in _VALID_KEYS) or ("provider", "model")
        over = _effective_overrides()
        rpm_raw = params.get("requests_per_minute", params.get("rpm"))
        if over.get("requests_per_minute") is not None:
            rpm = float(over["requests_per_minute"])
        else:
            rpm = float(0.0 if rpm_raw is None else rpm_raw)
        if over.get("max_in_flight") is not None:
            flight = int(over["max_in_flight"])
        elif params.get("max_in_flight") is not None:
            flight = int(params.get("max_in_flight"))
        else:
            flight = 8
        user = str(over.get("user") or params.get("user") or "default")
        provider = str(over.get("provider") or params.get("provider") or "")
        path_raw = params.get("state_path") or params.get("path")
        raw_timeout = params.get("timeout_s")
        timeout_s = None if raw_timeout is None else float(raw_timeout)
        if timeout_s is not None and timeout_s <= 0:
            raise ValueError("llm_scheduler timeout_s must be > 0, or unset to wait as long as it takes")
        burst = float(params.get("burst") or 0.0)
        return cls(
            max_in_flight=max(0, flight),
            requests_per_minute=max(0.0, rpm),
            keys=keys,
            user=user,
            provider=provider,
            state_path=resolve_state_path(path_raw) if path_raw else resolve_state_path(),
            timeout_s=timeout_s,
            burst=max(0.0, burst),
        )

    def enabled(self) -> bool:
        return self.max_in_flight > 0 or self.requests_per_minute > 0

    def capacity(self) -> float:
        """Calls the bucket holds: ``burst`` when set (1 spaces calls evenly), else a minute of calls."""
        if self.burst > 0:
            return max(1.0, self.burst)
        return max(self.requests_per_minute, float(self.max_in_flight or self.requests_per_minute), 1.0)

    def for_owner(self, owner: str) -> "SchedulerPolicy":
        """The same limits in buckets of their own: ``user`` joins the keys, so *owner* shares no slot with another."""
        keys = self.keys if "user" in self.keys else (*self.keys, "user")
        return replace(self, keys=keys, user=owner)

    def bucket_key(self, *, model: str = "", provider: str = "", user: str = "") -> str:
        parts: list[str] = []
        for dim in self.keys:
            if dim == "provider":
                parts.append(f"provider={provider or self.provider or 'default'}")
            elif dim == "model":
                parts.append(f"model={model or 'default'}")
            elif dim == "user":
                parts.append(f"user={user or self.user or 'default'}")
        return "|".join(parts) or "default"


def install_policy(policy: SchedulerPolicy | dict[str, Any] | None) -> SchedulerPolicy | None:
    """Process-global policy so judge completions share the runtime limiter."""
    global _POLICY
    if policy is None:
        _POLICY = None
        return None
    resolved = policy if isinstance(policy, SchedulerPolicy) else SchedulerPolicy.from_params(policy)
    _POLICY = resolved
    return resolved


def policy_from_pipeline(pipeline: list[dict[str, Any]] | None) -> SchedulerPolicy | None:
    """The policy a pipeline's scheduler middleware names, or ``None``. Installs nothing."""
    from mas.runtime.layers.pipeline import is_scheduler_middleware

    for step in pipeline or []:
        if isinstance(step, dict) and is_scheduler_middleware(step):
            return SchedulerPolicy.from_params(dict(step.get("params") or {}))
    return None


def current_policy() -> SchedulerPolicy | None:
    return _POLICY


def reset_policy() -> None:
    install_policy(None)


@contextmanager
def _locked_state(path: Path) -> Iterator[dict[str, Any]]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    lock_path.touch(exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock_handle:
        if fcntl is not None:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            try:
                raw = path.read_text(encoding="utf-8") if path.is_file() else "{}"
                data = json.loads(raw or "{}")
            except json.JSONDecodeError:
                data = {}
            if not isinstance(data, dict):
                data = {}
            yield data
            path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        finally:
            if fcntl is not None:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _live_leases(bucket: dict[str, Any]) -> list[dict[str, Any]]:
    live: list[dict[str, Any]] = []
    for lease in bucket.get("leases") or []:
        if not isinstance(lease, dict):
            continue
        pid = int(lease.get("pid") or 0)
        if pid <= 0 or not _pid_alive(pid):
            continue
        live.append(lease)
    return live


_SLOW_WAIT_S = 1.0  # a call that waited longer than this for a slot counts as slow


def _live_queue(bucket: dict[str, Any]) -> list[dict[str, Any]]:
    """The calls waiting for this bucket, in arrival order, without those whose process has died."""
    return [
        entry
        for entry in bucket.get("queue") or []
        if isinstance(entry, dict) and _pid_alive(int(entry.get("pid") or 0))
    ]


def _try_take(policy: SchedulerPolicy, key: str, waited: float = 0.0, ticket: str = "") -> float | None:
    """Acquire one slot. Return ``None`` on success, else seconds to wait. ``waited`` is what this call waited.

    Calls take slots in arrival order: a call joins the bucket's queue (``ticket``) and may take a free slot
    only when it is first in line, so a late call never overtakes an earlier one."""
    path = policy.state_path or resolve_state_path()
    with _locked_state(path) as data:
        buckets = data.setdefault("buckets", {})
        now = time.time()
        bucket = buckets.get(key) or {
            "tokens": policy.capacity()
            if policy.burst > 0
            else float(policy.requests_per_minute or policy.max_in_flight or 1),
            "updated": now,
            "leases": [],
        }
        rpm = policy.requests_per_minute
        if rpm > 0:
            elapsed = max(0.0, now - float(bucket.get("updated") or now))
            bucket["tokens"] = min(
                policy.capacity(),
                float(bucket.get("tokens") or 0.0) + elapsed * (rpm / 60.0),
            )
        bucket["updated"] = now
        leases = _live_leases(bucket)
        in_flight = len(leases)
        queue = _live_queue(bucket)
        if ticket and not any(entry.get("id") == ticket for entry in queue):
            queue.append({"id": ticket, "pid": os.getpid()})
        first = not ticket or queue[0].get("id") == ticket
        flight_ok = policy.max_in_flight <= 0 or in_flight < policy.max_in_flight
        rate_ok = rpm <= 0 or float(bucket.get("tokens") or 0.0) >= 1.0
        if first and flight_ok and rate_ok:
            bucket["queue"] = [entry for entry in queue if entry.get("id") != ticket]
            leases.append({"pid": os.getpid(), "since": now})
            bucket["leases"] = leases
            bucket["in_flight"] = len(leases)
            if rpm > 0:
                bucket["tokens"] = float(bucket.get("tokens") or 0.0) - 1.0
            # What the pacing cost the calls, shared by every process through this file.
            bucket["waited_calls"] = int(bucket.get("waited_calls") or 0) + 1
            bucket["waited_s"] = float(bucket.get("waited_s") or 0.0) + waited
            bucket["slow_calls"] = int(bucket.get("slow_calls") or 0) + (1 if waited > _SLOW_WAIT_S else 0)
            buckets[key] = bucket
            return None
        bucket["leases"] = leases
        bucket["queue"] = queue
        bucket["in_flight"] = in_flight
        buckets[key] = bucket
        if not flight_ok or not first:
            return 0.05
        if rpm > 0:  # until the next token: the calls leave one by one, not all on the next poll
            return min(1.0, max(0.005, (1.0 - float(bucket.get("tokens") or 0.0)) * 60.0 / rpm))
        return 0.05


def _release(policy: SchedulerPolicy, key: str) -> None:
    path = policy.state_path or resolve_state_path()
    if not path.is_file() and not path.with_name(path.name + ".lock").is_file():
        return
    with _locked_state(path) as data:
        buckets = data.setdefault("buckets", {})
        bucket = buckets.get(key)
        if not isinstance(bucket, dict):
            return
        leases = _live_leases(bucket)
        pid = os.getpid()
        for index in range(len(leases) - 1, -1, -1):
            if int(leases[index].get("pid") or 0) == pid:
                leases.pop(index)
                break
        else:
            if leases:
                leases.pop()
        bucket["leases"] = leases
        bucket["in_flight"] = len(leases)
        buckets[key] = bucket


def _asked(wait: float | None, deadline: float | None) -> tuple[str, float]:
    """What the store said, as an input of the ``slot`` table and the seconds to sleep if it comes to that (the clock
    says whether the deadline is past; the table says what that means)."""
    if wait is None:
        return "granted", 0.0
    left = None if deadline is None else deadline - clock.monotonic()
    if left is not None and left <= 0:
        return "expired", 0.0
    return "busy", wait if left is None else min(wait, max(0.0, left))  # never past the bound


def _leave_queue(policy: SchedulerPolicy, key: str, ticket: str) -> None:
    """Drop a call that stops waiting (timeout, cancelled run) so it does not block the calls behind it."""
    with _locked_state(policy.state_path or resolve_state_path()) as data:
        bucket = (data.setdefault("buckets", {})).get(key)
        if isinstance(bucket, dict):
            bucket["queue"] = [e for e in bucket.get("queue") or [] if isinstance(e, dict) and e.get("id") != ticket]


def _timed_out(pol: SchedulerPolicy, key: str, name: str = "llm_scheduler") -> TimeoutError:
    return TimeoutError(
        f"{name} timed out waiting for slot key={key!r} "
        f"(max_in_flight={pol.max_in_flight}, rpm={pol.requests_per_minute})"
    )


class _Nap:
    """What E-CLOCK calls when the ``slot`` table says ``sleep``."""

    def __init__(self, seconds: float, nap: Any) -> None:
        self.seconds, self.nap = seconds, nap

    def wait(self) -> Any:
        return self.nap(self.seconds)


_Begun = tuple[SchedulerPolicy, str, float, "float | None", str, str]


def _begin(
    model: str, provider: str, user: str, policy: SchedulerPolicy | None, bucket: str | None = None, name: str = ""
) -> _Begun | None:
    """What both ``acquire`` forms start from, or ``None`` when no limit applies.

    ``bucket`` names the bucket outright (a tool group); without it the key is built from model, provider and user.
    The ticket puts the call in the bucket's queue, so calls take slots in arrival order."""
    pol = policy or current_policy()
    if pol is None or not pol.enabled():
        return None
    key = bucket or pol.bucket_key(model=model, provider=provider, user=user)
    began = clock.monotonic()
    deadline = None if pol.timeout_s is None else began + pol.timeout_s
    return pol, key, began, deadline, uuid.uuid4().hex, name or "llm_scheduler"


def _attempt(pol: SchedulerPolicy, key: str, began: float, deadline: float | None, ticket: str) -> tuple[Any, float]:
    """One try at a slot: the event the ``slot`` table is given and the seconds it may sleep."""
    with _LOCK:
        wait = _try_take(pol, key, clock.monotonic() - began, ticket)
    return _asked(wait, deadline)


def _outcome(out: str, pol: SchedulerPolicy, key: str, name: str) -> bool:
    """True when the slot is held; raises on the timeout; False to try again."""
    if out == "timeout":
        raise _timed_out(pol, key, name)
    return out == "hold"


def _abandon(begun: _Begun | None) -> None:
    """A wait that ends without a slot (timeout, interrupt, cancelled run) leaves the line."""
    if begun is not None:
        pol, key, _began, _deadline, ticket, _name = begun
        _leave_queue(pol, key, ticket)


def _slot(begun: _Begun | None):
    """The wait for a slot, with no sleeping in it: each try yields ``(run, event, seconds)`` (the ``slot`` table's
    input and how long it may sleep) and takes the table's output back; it returns the bucket key."""
    if begun is None:
        return None
    pol, key, began, deadline, ticket, name = begun
    run = Run("slot")
    while True:
        event, seconds = _attempt(pol, key, began, deadline, ticket)
        if _outcome((yield run, event, seconds), pol, key, name):
            return key


def acquire(
    *,
    model: str = "",
    provider: str = "",
    user: str = "",
    policy: SchedulerPolicy | None = None,
    bucket: str | None = None,
    name: str = "llm_scheduler",
) -> str | None:
    """Block until a slot is available, in arrival order. Returns the bucket key, or None if unlimited.

    ``bucket`` names the bucket outright (a tool group); without it the key is built from model, provider and user.
    """
    begun = _begin(model, provider, user, policy, bucket, name)
    steps = _slot(begun)
    try:
        run, event, seconds = next(steps)
        while True:  # a sleep: E-CLOCK waits, the table takes the tick
            run, event, seconds = steps.send(run.drive(event, _Nap(seconds, clock.sleep))[0])
    except StopIteration as stop:
        return stop.value
    except BaseException:  # a timeout or an interrupt must not leave a ticket ahead of the others
        _abandon(begun)
        raise


async def acquire_async(
    *,
    model: str = "",
    provider: str = "",
    user: str = "",
    policy: SchedulerPolicy | None = None,
    bucket: str | None = None,
    name: str = "llm_scheduler",
) -> str | None:
    begun = _begin(model, provider, user, policy, bucket, name)
    steps = _slot(begun)
    try:
        run, event, seconds = next(steps)
        while True:
            run, event, seconds = steps.send((await run.adrive(event, _Nap(seconds, clock.asleep)))[0])
    except StopIteration as stop:
        return stop.value
    except BaseException:  # includes CancelledError: a cancelled run leaves the line
        _abandon(begun)
        raise


def wait_totals(path: str | Path | None = None) -> tuple[int, float, int]:
    """Calls that took a slot, the seconds they waited, and how many waited over a second: the sum over the
    buckets of the shared store, so it counts every process. Take it before and after a batch and give both to
    ``wait_summary``."""
    store = resolve_state_path(path)
    try:
        buckets = json.loads(store.read_text(encoding="utf-8") or "{}").get("buckets") or {}
    except (OSError, ValueError, AttributeError):
        return 0, 0.0, 0
    rows = [b for b in buckets.values() if isinstance(b, dict)]
    return (
        sum(int(b.get("waited_calls") or 0) for b in rows),
        sum(float(b.get("waited_s") or 0.0) for b in rows),
        sum(int(b.get("slow_calls") or 0) for b in rows),
    )


def wait_summary(before: tuple[int, float, int], after: tuple[int, float, int]) -> str:
    """What pacing cost the calls between two ``wait_totals``; empty when no call took a slot."""
    calls, seconds, slow = after[0] - before[0], after[1] - before[1], after[2] - before[2]
    if calls <= 0:
        return ""
    return f"{calls} calls paced, mean wait {seconds / calls:.2f} s, {slow} waited over {_SLOW_WAIT_S:.0f} s"


def release(key: str | None, *, policy: SchedulerPolicy | None = None) -> None:
    if not key:
        return
    pol = policy or current_policy()
    if pol is None:
        return
    with _LOCK:
        _release(pol, key)


@contextmanager
def llm_slot(
    *,
    model: str = "",
    provider: str = "",
    user: str = "",
    policy: SchedulerPolicy | None = None,
) -> Iterator[str | None]:
    key = acquire(model=model, provider=provider, user=user, policy=policy)
    try:
        yield key
    finally:
        release(key, policy=policy)


def infer_model(engine: Any) -> str:
    from mas.runtime.layers.pipeline import call_model

    model = call_model(engine)
    if model:
        return model
    return str(_OVERRIDES.get("model") or "")


def infer_provider(engine: Any, fallback: str = "") -> str:
    if fallback:
        return fallback
    override = str(_OVERRIDES.get("provider") or "")
    if override:
        return override
    from urllib.parse import urlparse

    from mas.runtime.layers.pipeline import call_api_base

    text = call_api_base(engine)
    if not text:
        return "default"
    if "://" in text:
        host = urlparse(text).hostname
        if host:
            return host
    return text
