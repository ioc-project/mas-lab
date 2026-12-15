#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The user I/O contract conformance kit.

A tool that tells the user how far a delegated job is raises a signal; the wrapper hands it to the agent's user I/O
contract, ``send_progress_update(...)``. It is egress only and never waits: the tool call returns at once whoever is
watching, the update reaches whoever watches the session, and an update is not a question (no human is asked to answer
it, nothing resumes on it).

To see what was delivered the kit finds the registry the plugin hands updates to (its ``_registry``, with
``get_pending_user_updates_for_session`` and ``has_pending``). A contract with no such registry is only asked, and the
invariants that read what was delivered are reported as not checked.

Run it from the command line, ``mas-ctl verify --plugin user_io_contract registry``, or in pytest::

    class TestMyContract(UserIoContractConformance):
        plugin_class = MyContract
"""

from __future__ import annotations

import copy
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
from mas.testkit.contracts.base import NotChecked, make_registry, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class UserIoContractSubject:
    make: Callable[[], Any]
    name: str


def registry_of(plugin: Any) -> Any | None:
    reg = getattr(plugin, "_registry", None)
    needed = ("get_pending_user_updates_for_session", "has_pending")
    return reg if reg is not None and all(callable(getattr(reg, a, None)) for a in needed) else None


def _session() -> str:
    return f"kit-{uuid.uuid4().hex}"


def send(plugin: Any, **over: Any) -> Any:
    kw: dict[str, Any] = {
        "message": "Step 2 of 5 done",
        "session_id": _session(),
        "agent_id": "agent-a",
        "correlation_id": 1,
        "requesting_user_id": "user-1",
        "involved_agents": ["agent-a", "agent-b"],
        "metadata": {"step": 2, "of": [5], "nested": {"k": None}},
    } | over
    return plugin.send_progress_update(**kw)


MESSAGES = ("", "x", "Step 2 of 5 done", "é密🔑 \n two lines", "m" * 100_000)


def _delivered(reg: Any, session: str, agent: str = "agent-a") -> list[Any]:
    return list(reg.get_pending_user_updates_for_session(session).get(agent, []))


@invariant("UI-01", "It returns at once and never raises, for any message and any metadata: a tool call does not wait.")
def _prompt(s: UserIoContractSubject) -> None:
    p = s.make()
    errors: list[BaseException] = []
    done = [0]

    def run() -> None:
        try:
            for message in MESSAGES:
                for involved in ([], ["a"], ["a", "b", "c"]):
                    for metadata in ({}, {"k": "v"}, {"é": [1, {"x": None}]}):
                        send(p, message=message, involved_agents=involved, metadata=metadata)
                        done[0] += 1
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(3.0)
    assert not t.is_alive(), f"it did not return within 3 s ({done[0]} updates sent): a progress update must not wait"
    if errors:
        raise AssertionError(f"it raised {type(errors[0]).__name__}: {errors[0]}")


@invariant("UI-02", "It changes nothing it is given: the involved agents and the metadata stay as they were.")
def _no_mutation(s: UserIoContractSubject) -> None:
    p = s.make()
    involved, metadata = ["a", "b"], {"k": [1, 2], "n": {"x": 1}}
    before = copy.deepcopy((involved, metadata))
    send(p, involved_agents=involved, metadata=metadata)
    assert (involved, metadata) == before, "it changed the involved agents or the metadata it was given"


@invariant("UI-03", "What was sent is what is delivered: message, agent, correlation id, involved agents and metadata.")
def _delivered_whole(s: UserIoContractSubject) -> None:
    p = s.make()
    reg = registry_of(p)
    if reg is None:
        raise NotChecked("the contract has no registry the kit can read what was delivered from")
    for n, message in enumerate(MESSAGES):
        session = _session()
        involved, metadata = ["agent-a", "b", "é"], {"step": n, "nested": {"k": [1, None]}}
        send(p, message=message, session_id=session, correlation_id=n + 1, involved_agents=involved, metadata=metadata)
        got = _delivered(reg, session)
        assert len(got) == 1, f"one update was sent and {len(got)} were delivered"
        u = got[0]
        assert u.message == message, f"the message came out changed ({len(u.message)} of {len(message)} characters)"
        assert u.correlation_id == n + 1, f"the correlation id came out {u.correlation_id}"
        assert list(u.involved_agents) == involved, f"the involved agents came out {list(u.involved_agents)}"
        assert dict(u.metadata) == metadata, f"the metadata came out {dict(u.metadata)}"
        assert u.user_name == "user-1", f"the user came out {u.user_name!r}"


@invariant("UI-04", "An update reaches the session it was sent for and no other.")
def _sessions(s: UserIoContractSubject) -> None:
    p = s.make()
    reg = registry_of(p)
    if reg is None:
        raise NotChecked("the contract has no registry the kit can read what was delivered from")
    one, two = _session(), _session()
    send(p, session_id=one, message="for one")
    send(p, session_id=two, message="for two", agent_id="agent-b")
    assert [u.message for u in _delivered(reg, one)] == ["for one"], "the update of one session is not in that session"
    assert _delivered(reg, one, "agent-b") == [], "an update of another session was delivered to this one"
    assert [u.message for u in _delivered(reg, two, "agent-b")] == ["for two"], "the second session misses its update"
    assert _delivered(reg, _session()) == [], "a session that was sent nothing has an update"


@invariant("UI-05", "An update is not a question: it leaves nothing pending for a human to answer.")
def _not_a_question(s: UserIoContractSubject) -> None:
    p = s.make()
    reg = registry_of(p)
    if reg is None:
        raise NotChecked("the contract has no registry the kit can look in")
    session = _session()
    send(p, session_id=session)
    assert not reg.has_pending(session), "a progress update left a question pending for the session"


@invariant(
    "UI-06", "What is delivered is a copy: changing the lists and maps that were sent changes nothing delivered."
)
def _copied(s: UserIoContractSubject) -> None:
    p = s.make()
    reg = registry_of(p)
    if reg is None:
        raise NotChecked("the contract has no registry the kit can read what was delivered from")
    session = _session()
    involved, metadata = ["a", "b"], {"k": ["v"], "n": 1}
    send(p, session_id=session, involved_agents=involved, metadata=metadata)
    involved.append("late")
    metadata["k"].append("late")
    metadata["n"] = 99
    (u,) = _delivered(reg, session)
    assert list(u.involved_agents) == ["a", "b"], "the involved agents changed after the update was sent"
    assert dict(u.metadata) == {"k": ["v"], "n": 1}, "the metadata changed after the update was sent"


@invariant(
    "UI-07", "Updates of one agent in one session, with different correlation ids, are all delivered and kept apart."
)
def _kept_apart(s: UserIoContractSubject) -> None:
    p = s.make()
    reg = registry_of(p)
    if reg is None:
        raise NotChecked("the contract has no registry the kit can read what was delivered from")
    session = _session()
    for cid in (1, 2, 3, 10**9):
        send(p, session_id=session, correlation_id=cid, message=f"update {cid}")
    got = {u.correlation_id: u.message for u in _delivered(reg, session)}
    assert got == {1: "update 1", 2: "update 2", 3: "update 3", 10**9: "update 1000000000"}, (
        f"four updates with four correlation ids were delivered as {got}"
    )


@invariant(
    "UI-08",
    "A secret handed in as an opaque value (in the message's printout or in the metadata, at any depth) is "
    "delivered opaque: nothing that is delivered holds its bytes.",
)
def _no_secret(s: UserIoContractSubject) -> None:
    import json

    from mas.runtime.secrets.value import SecretValue

    p = s.make()
    reg = registry_of(p)
    if reg is None:
        raise NotChecked("the contract has no registry the kit can read what was delivered from")
    word = "Upd4te-S3cret-5d1f"
    secret = SecretValue(word.encode(), name="kit-token")
    session = _session()
    send(
        p,
        session_id=session,
        message=f"using {secret} for the call",
        metadata={"token": secret, "nested": {"list": [1, secret, {"deep": secret}]}, "plain": "ok"},
    )
    (u,) = _delivered(reg, session)
    shown = [repr(u), str(u), json.dumps(getattr(u, "__dict__", {}), default=repr), repr(dict(u.metadata)), u.message]
    for text in shown:
        assert word not in text and word.encode().hex() not in text, (
            f"the delivered update shows the secret: {text[:200]!r}"
        )

    def walk(x: Any) -> list[Any]:
        if isinstance(x, dict):
            return [v for item in x.values() for v in walk(item)]
        if isinstance(x, (list, tuple)):
            return [v for item in x for v in walk(item)]
        return [x]

    for leaf in walk(dict(u.metadata)):
        assert not (
            isinstance(leaf, (str, bytes)) and word in (leaf if isinstance(leaf, str) else leaf.decode("latin-1"))
        ), "a secret in the metadata was delivered as plain text"


@invariant(
    "UI-09",
    "What it returns to the tool is plain data the model can be shown: through the real tool wrapper the receipt is "
    "JSON-serialisable, whatever it is, and holds no secret handed in as an opaque value.",
)
def _receipt_opaque(s: UserIoContractSubject) -> None:
    import json

    from mas.library.standard.plugins.system_tools.wrappers import SystemToolUserUpdateWrapper
    from mas.runtime.secrets.value import SecretValue
    from mas.runtime.system_tools.signal import InformUserSignal

    word = "Rc3ipt-S3cret-91ab"
    secret = SecretValue(word.encode(), name="kit-token")

    class Tool:
        def __init__(self, signal: Any) -> None:
            self.signal = signal

        def execute(self, **kwargs: Any) -> Any:
            raise self.signal

    p = s.make()
    for n, (message, metadata) in enumerate(
        [
            ("Step 2 of 5", {}),
            ("é密🔑 \n two lines", {"step": 2, "nested": {"k": [1, None]}}),
            (f"using {secret}", {"token": secret, "list": [secret, {"deep": secret}]}),
        ]
    ):
        signal = InformUserSignal(message=message, user_name="user-1", involved_agents=["a", "b"], metadata=metadata)
        wrapper = SystemToolUserUpdateWrapper(Tool(signal), user_io_contract=p)
        ctx = SimpleNamespace(session_id=_session(), agent_id="agent-a", correlation_id=n + 1)
        result = wrapper.on_execute_tool("inform_user", {}, ctx=ctx, user="user-1")
        receipt = result["receipt"]
        try:
            text = json.dumps(receipt)
        except (TypeError, ValueError) as exc:
            raise AssertionError(f"the receipt {receipt!r:.80} is not plain data: {exc}") from exc
        assert word not in text and word.encode().hex() not in text, "the receipt holds the secret that was sent"
        assert result.get("blocking") is False and result.get("status") == "sent", "the tool did not get a sent update"


@invariant(
    "UI-10",
    "Updates reach a watcher in the order they were sent, once each: the delivered list and a subscriber both see "
    "the order of the sends, not an order of ids or of agents.",
)
def _ordered(s: UserIoContractSubject) -> None:
    p = s.make()
    reg = registry_of(p)
    if reg is None:
        raise NotChecked("the contract has no registry the kit can read what was delivered from")
    heard: list[Any] = []
    subscribe = getattr(reg, "subscribe_user_update", None)
    if callable(subscribe):
        subscribe(heard.append)
    session = _session()
    order = [(5, "agent-a"), (1, "agent-a"), (9, "agent-a"), (3, "agent-a"), (2, "agent-a"), (7, "agent-a")]
    for n, (cid, agent) in enumerate(order):
        send(p, session_id=session, agent_id=agent, correlation_id=cid, message=f"update {n}")
    want = [f"update {n}" for n in range(len(order))]
    got = [u.message for u in _delivered(reg, session)]
    assert got == want, f"six updates were sent in the order {want} and delivered as {got}"
    if callable(subscribe):
        seen = [u.message for u in heard if u.session_id == session]
        assert seen == want, f"a subscriber was told of the updates as {seen}, not in the order they were sent"


def run_invariants(subject: UserIoContractSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class UserIoContractConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> UserIoContractSubject:
        return UserIoContractSubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except NotChecked:
            pytest.skip("not applicable")
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
