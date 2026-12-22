#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The APIs a plugin may use, and the gate that keeps it to the ones it declared.

A plugin never touches a state machine. It calls an API the host builds for it; the API sends one input to the
machine; the machine moves the state. The host builds each API from what the plugin *declared* (``USES``), once, when
it wires the plugin:

* a declared API is the host's own bound function, so a call costs what the call costs and nothing is checked on the
  way (the gate was passed at wiring);
* an undeclared API is a refuser: it raises :class:`ApiNotDeclared`, leaves a trace event (``api_refused``) and goes no
  further, so the machine behind it never sees an input.

APIs come in two levels. A *group* (``timers``, ``children``, ``identity``...) holds *APIs* (``timers.arm``). A plugin
declares a whole group or single APIs of it. :data:`GROUPS` is the one closed list: what each API is, which input of
which machine it drives, and which kinds of plugin may declare it. :data:`HOST_ONLY` lists the inputs no plugin may
reach (the clock, the lifecycle, a person's answer): no API exists for them.

Declaring is necessary, never sufficient: a Control or the governance chain can still refuse what a plugin declared.

Debug mode (``engine.api_debug: true`` in the RuntimeEngine spec, or :func:`set_debug`; off by default; the old
``MAS_API_DEBUG`` still works for one release, with a warning) adds what a production run does without: every
call of a declared API is checked against the declaration again, and a refusal
checks that the state behind the API did not move. It costs per call; it is for tests and for finding a host that
wires an API wrongly. It is not a sandbox:
a plugin in the same process can still import what it likes. The test kit's guards catch that.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

logger = logging.getLogger(__name__)

EVENT = "api_refused"


# --- the vocabulary -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ApiSpec:
    """One API: its name, the machine inputs it drives, and the kinds of plugin that may declare it."""

    group: str
    name: str
    drives: tuple[str, ...]
    kinds: frozenset[str]
    doc: str = ""

    @property
    def full(self) -> str:
        return f"{self.group}.{self.name}"


def _g(group: str, kinds: str, rows: Iterable[tuple[str, str, str]]) -> dict[str, ApiSpec]:
    k = frozenset(kinds.split())
    return {name: ApiSpec(group, name, tuple(x for x in drives.split() if x), k, doc) for name, drives, doc in rows}


#: group -> api -> spec. An input named ``machine.input`` is one of a table in ``mas.testkit.machines`` (or the
#: ``children`` / ``wallet`` tables). ``-`` stands for an effect outside any machine of the table (checked by a guard).
GROUPS: dict[str, dict[str, ApiSpec]] = {
    "timers": _g(
        "timers",
        "system_plugin design_pattern engine_tool_provider tool_provider",
        [
            ("arm", "timer_inbox.arm_a timer_inbox.arm_b host_flow.arm", "arm a timer (an armed one is replaced)"),
            ("cancel", "timer_inbox.cancel_a timer_inbox.cancel_b host_flow.cancel", "cancel a timer"),
            ("list", "-", "read which timers are armed"),
        ],
    ),
    "inbox": _g(
        "inbox",
        "receive_api",
        [
            ("enqueue", "-", "queue a message that arrived"),
            ("wake", "-", "start a turn because a message arrived (wakes_on_enqueue)"),
            ("refuse", "-", "answer a message with a refusal instead of serving it (refuses_messages)"),
        ],
    ),
    "delegation": {
        **_g(
            "delegation",
            "send_api agent_comm engine_tool_provider",
            [
                ("send", "activation.delegate", "send a message to a peer, fire and forget"),
                ("send_wait", "activation.delegate", "send and wait for the answer (delegates)"),
                ("answer", "activation.answer", "bring an answer back without sending (a roster, a link)"),
                ("group", "-", "send to a group of peers: the host fans the send out to its members"),
            ],
        ),
        **_g(
            "delegation",
            "agent_comm",
            [
                ("sender", "-", "carry the sender of a message (CARRIES_SENDER)"),
                ("headers", "-", "carry the headers a caller put on a message (CARRIES_HEADERS)"),
            ],
        ),
    },
    "model": _g(
        "model",
        "summarizer design_pattern assembler",
        [
            (
                "call",
                "dp_scheduler.llm_stop dp_scheduler.llm_tool dp_scheduler.llm_tool_held dp_scheduler.llm_error",
                "call the model",
            )
        ],
    ),
    "tools": _g(
        "tools",
        "design_pattern tool_provider engine_tool_provider",
        [
            (
                "call",
                "dp_scheduler.tool_result dp_scheduler.tool_error dp_batch.a_result dp_batch.h_result "
                "dp_batch.c_result dp_batch_retry.a_result dp_batch_retry.b_result dp_batch_retry.c_result",
                "ask for a tool call",
            ),
        ],
    ),
    "steer": _g(
        "steer",
        "design_pattern",
        [
            ("interrupt", "dp_scheduler.steer", "accept a steer that stops the run"),
            ("redirect", "dp_scheduler.steer_mid dp_scheduler.steer_held", "accept a steer in the middle of a turn"),
        ],
    ),
    "hitl": _g(
        "hitl",
        "hitl_contract governance",
        [
            ("ask", "-", "put a question to a person and wait"),
            ("answer_by_itself", "-", "answer with no person (ANSWERS_BY_ITSELF)"),
        ],
    ),
    "children": _g(
        "children",
        "engine_tool_provider",
        [
            ("spawn", "children.spawn", "start a child agent from a template"),
            ("run", "children.run", "run one turn of a child"),
            ("stop", "children.stop", "end a child and release it"),
        ],
    ),
    "identity": _g(
        "identity",
        "identity_scheme",
        [
            ("describe", "wallet.describe", "give the public view of an identity"),
            ("verify", "wallet.verify", "check what an inbound caller shows"),
            ("sign", "wallet.sign", "sign a request"),
            ("handshake", "wallet.handshake", "answer a handshake"),
            ("revoke", "wallet.revoke", "revoke an identity"),
            ("delegate", "wallet.delegate", "derive a narrower identity"),
            ("issue", "wallet.issue", "list the subjects the wallet can present"),
        ],
    ),
    "export": _g(
        "export",
        "observability",
        [("emit", "-", "send events to a collector outside the process (EXPORTS_TO_COLLECTOR)")],
    ),
    "process": _g(
        "process",
        "agent_loop",
        [("start", "-", "start an operating-system process (STARTS_PROCESS)")],
    ),
    "state": _g(
        "state",
        "memory checkpoint_store",
        [
            ("save", "-", "write a checkpoint of the plugin's state"),
            ("restore", "-", "read one back"),
        ],
    ),
}

#: Inputs no plugin may reach, and who owns them. No API exists for any of these.
HOST_ONLY: dict[str, tuple[str, ...]] = {
    "the clock": (
        "timer_inbox.fire_a",
        "timer_inbox.fire_b",
        "timer_inbox.stale_a",
        "timer_inbox.stale_b",
        "host_flow.fire",
        "host_flow.stale",
    ),
    "the lifecycle": (
        "dp_scheduler.pause",
        "dp_scheduler.resume",
        "dp_scheduler.abort",
        "dp_batch.pause",
        "dp_batch.resume",
        "dp_batch.abort",
        "dp_batch_retry.pause",
        "dp_batch_retry.resume",
        "dp_batch_retry.abort",
    ),
    "the host's own assembly": (
        # The host calls the assembler and the context manager and uses what they return; they call nothing, so there
        # is no API to gate. A tool provider is served the same way.
        "dp_scheduler.ctx",
        "dp_scheduler.ctx_blocked",
        # what the host's governance chain does with the first model call, and a design pattern that fails while it
        # takes the user's text (the host undoes the step): the host decides, no plugin calls anything
        "dp_scheduler.ctx_held",
        "dp_scheduler.ctx_ended",
        "dp_scheduler.user_fails",
    ),
    "a person": (
        "dp_scheduler.hitl_allow",
        "dp_scheduler.hitl_schedule",
        "dp_scheduler.hitl_skip",
        "dp_scheduler.hitl_block",
        "dp_scheduler.hitl_terminate",
        "dp_scheduler.hitl_unknown",
        "dp_batch.allow",
        "dp_batch.skip",
        "dp_batch.block",
    ),
    "the session's checkpoint": (
        # the kernel allocates ids, counts calls and holds results for a human; a session checkpoints and restores it
        "checkpoint.call",
        "checkpoint.hold",
        "checkpoint.resolve",
        "checkpoint.snapshot",
        "checkpoint.restore",
    ),
    "the host's own queue": ("dp_scheduler.stale", "dp_scheduler.late"),
}

#: Every API by its full name.
ALL: dict[str, ApiSpec] = {spec.full: spec for apis in GROUPS.values() for spec in apis.values()}


def known(name: str) -> bool:
    """Is ``name`` a group or a ``group.api`` of the vocabulary?"""
    group, _, api = name.partition(".")
    return group in GROUPS and (not api or api in GROUPS[group])


def expand(names: Iterable[str]) -> frozenset[str]:
    """Groups opened into their APIs; a name outside the vocabulary is an error (a typo never means undeclared)."""
    out: set[str] = set()
    for name in names:
        if not known(name):
            raise ValueError(f"unknown API {name!r}: the vocabulary is {sorted(GROUPS)} or group.api")
        group, _, api = name.partition(".")
        if api:
            out.add(name)
        else:
            out.update(f"{group}.{a}" for a in GROUPS[group])
    return frozenset(out)


# --- declaring ------------------------------------------------------------------------------------------------------

_WARNED: set[tuple[type, str]] = set()

#: Flags a plugin class set before ``USES`` existed, read for one release: a flag set on a class stands for the APIs
#: it names. Setting both a flag and ``USES`` that disagree is an error.
LEGACY_FLAGS: dict[str, dict[str, tuple[str, ...]]] = {
    "engine_tool_provider": {"STARTS_CHILDREN": ("children",)},
    "receive_api": {"wakes_on_enqueue": ("inbox.wake",), "refuses_messages": ("inbox.refuse",)},
    "send_api": {"delegates": ("delegation.send_wait",)},
    "agent_comm": {"CARRIES_SENDER": ("delegation.sender",), "CARRIES_HEADERS": ("delegation.headers",)},
    "hitl_contract": {"ANSWERS_BY_ITSELF": ("hitl.answer_by_itself",)},
    "observability": {"EXPORTS_TO_COLLECTOR": ("export.emit",)},
    "agent_loop": {"STARTS_PROCESS": ("process.start",)},
    "design_pattern": {"ARMS_TIMERS": ("timers",), "SENDS_TOOL_CALLS": ("tools.call",)},
}

#: Identity capabilities (``capabilities`` of a scheme) and the API each is.
IDENTITY_CAPS = ("describe", "verify", "sign", "handshake", "revoke", "delegate", "issue")


def declared_uses(cls: type, kind: str) -> frozenset[str]:
    """The APIs the class of a plugin of ``kind`` declares: its ``USES`` (groups opened), plus the flags it still sets.

    Checked: every name is in the vocabulary, every API is one ``kind`` may declare."""
    explicit = expand(getattr(cls, "USES", ()) or ())
    legacy: set[str] = set()
    for flag, apis in LEGACY_FLAGS.get(kind, {}).items():
        if getattr(cls, flag, False) is True:
            legacy |= expand(apis)
    if kind == "identity_scheme":  # a scheme's ``capabilities`` is its declaration, not a legacy flag
        explicit |= {f"identity.{c}" for c in getattr(cls, "capabilities", ()) if c in IDENTITY_CAPS}
    if legacy and not explicit:
        key = (cls, kind)
        if key not in _WARNED:
            _WARNED.add(key)
            logger.warning(
                "%s declares its %s APIs with flags only (%s): add USES = frozenset({...}); the flags stop counting "
                "in the next release",
                cls.__name__,
                kind,
                ", ".join(sorted(legacy)),
            )
    elif legacy and explicit and legacy - explicit:
        raise ValueError(
            f"{cls.__name__}: the flags it sets declare {sorted(legacy - explicit)}, which its USES does not"
        )
    uses = explicit | legacy
    for name in uses:
        if kind not in ALL[name].kinds:
            raise ValueError(f"{cls.__name__} ({kind}) declares {name}, which a {kind} may not declare")
    return frozenset(uses)


# --- refusing -------------------------------------------------------------------------------------------------------


class ApiNotDeclared(RuntimeError):
    """A plugin called an API it did not declare. Names only: never an argument, an id or a value."""

    def __init__(self, kind: str, plugin: str, api: str, why: str = "not_declared") -> None:
        self.kind, self.plugin, self.api, self.why = kind, plugin, api, why
        super().__init__(f"{kind}/{plugin} may not use {api!r} ({why.replace('_', ' ')})")


def _debug_default() -> bool:
    """The old switch, ``MAS_API_DEBUG`` in the host environment. Still read for one release, with a warning: the
    setting is ``engine.api_debug`` of the RuntimeEngine spec."""
    import warnings

    from mas.runtime import hostenv

    on = str(hostenv.get("MAS_API_DEBUG") or "").strip().lower() in {"1", "true", "yes", "on"}
    if on:
        warnings.warn(
            "MAS_API_DEBUG is deprecated: set engine.api_debug: true in the RuntimeEngine spec",
            DeprecationWarning,
            stacklevel=3,
        )
    return on


_debug: bool | None = None  # None: ask the host environment each time an API is built (never on a call)


def set_debug(on: bool | None) -> bool | None:
    """Turn the per-call checks on or off for the APIs built from now on (``None``: follow ``MAS_API_DEBUG``).
    Returns the old setting."""
    global _debug
    old, _debug = _debug, on
    return old


def debug() -> bool:
    return _debug_default() if _debug is None else _debug


def _emit(event: dict[str, Any]) -> None:
    """The default sink: the run's event stream (what the trace and the UI read) and the pipeline channel."""
    from mas.runtime.boundary.obs.event_stream import emit_to_channel, publish_event

    publish_event(event)
    emit_to_channel(event)


class Api:
    """What a plugin is handed: one namespace per group, each holding the doors of that group.

    ``declared`` is the set of full names the plugin may use; ``refused`` counts refusals (kept even when no trace is
    attached, so a refusal is never silent). ``api.timers.arm(...)`` is the host's bound function when declared."""

    def __init__(self, kind: str, plugin: str, declared: frozenset[str]) -> None:
        self.kind, self.plugin, self.declared, self.refused = kind, plugin, declared, 0
        self.groups: dict[str, SimpleNamespace] = {}

    def allows(self, name: str) -> bool:
        """Cold-path question (a host choosing what to wire); the hot path never asks it."""
        return name in self.declared


def build_api(
    kind: str,
    plugin: str,
    declared: Iterable[str],
    doors: Mapping[str, Callable[..., Any]],
    *,
    context: Mapping[str, Any] | None = None,
    emit: Callable[[dict[str, Any]], None] | None = None,
    probe: Callable[[], Any] | None = None,
    debug_on: bool | None = None,
    error: Callable[[str, str, str, str], Exception] | None = None,
) -> Api:
    """The API of one plugin: every API of the groups its ``kind`` may declare, wired once.

    ``doors`` maps a full name to the host's function. A declared API with a door is that function itself. A declared
    API the host offers no door for is a refuser with reason ``not_offered``. An undeclared one is a refuser with
    reason ``not_declared``. ``probe`` (debug mode) returns a snapshot of the state behind the APIs; a refusal must
    leave it equal. ``context`` (agent and session ids) rides on every event."""
    uses = frozenset(declared)
    bad = [n for n in uses if n not in ALL]
    if bad:
        raise ValueError(f"unknown API {sorted(bad)[0]!r}")
    api = Api(kind, plugin, uses)
    send = emit or _emit
    ctx = dict(context or {})
    check = debug() if debug_on is None else debug_on

    def refuser(name: str, reason: str) -> Callable[..., Any]:
        def refuse(*_a: Any, **_k: Any) -> Any:
            before = probe() if (check and probe) else None
            api.refused += 1
            event = {"event": EVENT, "kind": kind, "plugin": plugin, "api": name, "reason": reason, **ctx}
            try:
                send(event)
            except Exception:  # noqa: BLE001  (a refusal is raised even when the trace cannot be written)
                logger.debug("api_refused event could not be written", exc_info=True)
            if check and probe:
                assert probe() == before, f"{name}: a refused call moved the state behind it"
            raise (error or ApiNotDeclared)(kind, plugin, name, reason)

        refuse.__name__ = f"refuse_{name.replace('.', '_')}"
        return refuse

    def checked(name: str, door: Callable[..., Any]) -> Callable[..., Any]:
        def call(*a: Any, **k: Any) -> Any:
            assert name in api.declared, f"{name}: called but not declared"
            return door(*a, **k)

        call.__name__ = door.__name__
        return call

    for group, apis in GROUPS.items():
        if not any(kind in spec.kinds for spec in apis.values()):
            continue
        ns = SimpleNamespace()
        for name, spec in apis.items():
            if kind not in spec.kinds:
                continue
            full = spec.full
            if full not in uses:
                fn = refuser(full, "not_declared")
            elif full not in doors:
                fn = refuser(full, "not_offered")
            else:
                fn = checked(full, doors[full]) if check else doors[full]
            setattr(ns, name, fn)
        api.groups[group] = ns
        setattr(api, group, ns)
    return api
