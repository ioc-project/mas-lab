#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The user I/O contract kit is mutation-tested: each broken contract turns its named invariant red; registered pass."""

from __future__ import annotations

import copy
import threading

import pytest
from kit_rows import one_row
from mas.library.standard.lib.hitl.pending import HitlResolverRegistry, PendingUserUpdate
from mas.runtime.registry import get_registry
from mas.runtime.schema.hitl import HitlQuestionType
from mas.testkit.contracts.user_io_contract import (
    INVARIANTS,
    UserIoContractConformance,
    UserIoContractSubject,
    run_invariants,
)


class Good:
    def __init__(self) -> None:
        self._registry = HitlResolverRegistry()

    def send_progress_update(
        self, *, message, session_id, agent_id, correlation_id, requesting_user_id, involved_agents, metadata
    ):
        self._registry.register_user_update(
            session_id=session_id,
            agent_id=agent_id,
            correlation_id=correlation_id,
            message=message,
            user_name=requesting_user_id,
            involved_agents=copy.deepcopy(involved_agents),
            metadata=copy.deepcopy(metadata),
        )


class Blocks(Good):
    def send_progress_update(self, **kw):
        threading.Event().wait(30)
        super().send_progress_update(**kw)


class Mutates(Good):
    def send_progress_update(self, **kw):
        kw["involved_agents"].append("extra")
        kw["metadata"]["sent"] = True
        super().send_progress_update(**kw)


class Truncates(Good):
    def send_progress_update(self, **kw):
        super().send_progress_update(**{**kw, "message": kw["message"][:50]})


class SessionMix(Good):
    def send_progress_update(self, **kw):
        super().send_progress_update(**{**kw, "session_id": "shared"})


class Asks(Good):
    def send_progress_update(self, **kw):
        super().send_progress_update(**kw)
        self._registry.register(
            session_id=kw["session_id"],
            agent_id=kw["agent_id"],
            correlation_id=kw["correlation_id"],
            question=kw["message"],
            question_type=HitlQuestionType.CONFIRM,
            choices=[],
            context_data={},
        )


class Aliases(Good):
    def send_progress_update(self, **kw):
        key = (kw["session_id"], kw["agent_id"], kw["correlation_id"])
        self._registry._user_updates[key] = PendingUserUpdate(
            session_id=kw["session_id"],
            agent_id=kw["agent_id"],
            correlation_id=kw["correlation_id"],
            message=kw["message"],
            user_name=kw["requesting_user_id"],
            involved_agents=kw["involved_agents"],
            metadata=kw["metadata"],
        )


class Reveals(Good):
    """Flattens the metadata to plain data for the wire, and an opaque value to its text with it."""

    def send_progress_update(self, **kw):
        def plain(x):
            if hasattr(x, "reveal"):
                return x.reveal()
            if isinstance(x, dict):
                return {k: plain(v) for k, v in x.items()}
            if isinstance(x, list):
                return [plain(v) for v in x]
            return x

        super().send_progress_update(**{**kw, "metadata": plain(kw["metadata"])})


class Overwrites(Good):
    def send_progress_update(self, **kw):
        super().send_progress_update(**{**kw, "correlation_id": 0})


class OddReceipt(Good):
    """Returns an object that is not plain data as the receipt."""

    def send_progress_update(self, **kw):
        super().send_progress_update(**kw)
        return object()


class LeakyReceipt(Good):
    def send_progress_update(self, **kw):
        super().send_progress_update(**kw)
        return {
            "echo": str(kw["metadata"].get("token").reveal()) if hasattr(kw["metadata"].get("token"), "reveal") else ""
        }


class NoRegistry:
    """Delivers somewhere the kit cannot read."""

    def send_progress_update(self, **kw):
        return None


class SortedRegistry(HitlResolverRegistry):
    """Hands the updates of a session back sorted by correlation id."""

    def get_pending_user_updates_for_session(self, session_id):
        got = super().get_pending_user_updates_for_session(session_id)
        return {agent: sorted(items, key=lambda u: u.correlation_id) for agent, items in got.items()}


class Reorders(Good):
    def __init__(self) -> None:
        self._registry = SortedRegistry()


def verdict(cls: type, inv_id: str) -> str:
    row = one_row(run_invariants(UserIoContractSubject(cls, cls.__name__), [inv_id]))
    return row[2]


MUTANTS = [
    (Blocks, "UI-01"),
    (Mutates, "UI-02"),
    (Truncates, "UI-03"),
    (SessionMix, "UI-04"),
    (Asks, "UI-05"),
    (Aliases, "UI-06"),
    (Overwrites, "UI-07"),
    (Reveals, "UI-08"),
    (OddReceipt, "UI-09"),
    (LeakyReceipt, "UI-09"),
    (Reorders, "UI-10"),
]


@pytest.mark.parametrize("inv_id", ["UI-03", "UI-04", "UI-05", "UI-06", "UI-07", "UI-08", "UI-10"])
def test_a_contract_with_no_registry_fails_what_reads_deliveries(inv_id: str) -> None:
    row = one_row(run_invariants(UserIoContractSubject(NoRegistry, "NoRegistry"), [inv_id]))
    assert row[2] in ("fail", "error") and "gives no registry" in row[3], row


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(UserIoContractConformance):
    plugin_class = Good


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "user_io_contract")
