#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The host's doors for the groups that leave the process or wait on a person: ``process``, ``export``, ``hitl``.

A plugin of these kinds does not open the process, the socket or the question channel itself. It declares what it
needs (``USES``), the host builds its :class:`~mas.runtime.boundary.apis.Api` once (:func:`api_for`), and the
plugin calls the door:

* ``process.start`` -- :func:`start_process`: the one place a plugin-requested operating-system process is spawned,
  with exactly the environment it was given (nothing of the host's own is inherited), no shell, its own session;
* ``export.emit`` -- :func:`export_session`: the one place an exporter gets the HTTP session it sends to a
  collector with (no redirect followed, a loopback endpoint reached without proxy);
* ``hitl.ask`` -- :func:`ask`: put a question to a person through the resolver registry and wait for the answer;
* ``hitl.answer_by_itself`` -- :func:`answer_by_itself`: answer a question with no person; the host records that.

``tests/test_no_host_reads_outside_ctl.py`` lists this file as the spawn of ``process.start``: its env is the
caller's.
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from mas.runtime.boundary.apis import Api, build_api, declared_uses

logger = logging.getLogger(__name__)


def start_process(argv: Sequence[str], *, env: Mapping[str, str], cwd: str | None = None) -> subprocess.Popen[bytes]:
    """Start ``argv`` with ``env`` and nothing else of the host's: pipes on stdin and stdout, stderr discarded, no
    shell, a session of its own (so a stop reaches its children)."""
    return subprocess.Popen(  # noqa: S603 - no shell; the caller checked the executable; the env is the caller's
        list(argv),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=dict(env),
        cwd=cwd,
        shell=False,
        start_new_session=os.name == "posix",
    )


def export_session(endpoint: str) -> Any:
    """The HTTP session an exporter sends to the collector at ``endpoint`` with."""
    from mas.runtime.secrets.transport import requests_session_for

    return requests_session_for(endpoint)


def ask(
    *,
    question: str,
    session_id: str,
    agent_id: str,
    correlation_id: int,
    question_type: str,
    choices: list[str],
    context_data: dict[str, Any],
    timeout: float | None = None,
    registry: Any = None,
) -> dict[str, str]:
    """Register the question with the resolver registry and block until a person resolves it (or ``timeout``).

    Returns ``{"choice", "steering"}``; a question left unanswered raises :class:`TimeoutError`."""
    from mas.runtime.boundary.hitl.registry import get_hitl_resolver_registry
    from mas.runtime.schema.hitl import HitlQuestionType

    reg = registry if registry is not None else get_hitl_resolver_registry()
    resolved = threading.Event()
    result: dict[str, str | None] = {"choice": None, "steering": None}

    def callback(choice: str, steering: str) -> dict[str, str]:
        result["choice"], result["steering"] = choice, steering
        resolved.set()
        return {"status": "resolved", "choice": choice}

    reg.register(
        session_id=session_id,
        agent_id=agent_id,
        correlation_id=correlation_id,
        question=question,
        question_type=HitlQuestionType(question_type),
        choices=choices,
        context_data=context_data,
        resolver_callback=callback,
    )
    if not resolved.wait(timeout=timeout):
        try:
            reg.resolve(session_id, agent_id, correlation_id, choice="__timeout__", steering="timeout")
        except KeyError:
            pass
        raise TimeoutError(
            f"HITL request timed out after {timeout}s "
            f"(session={session_id}, agent={agent_id}, correlation_id={correlation_id}): {question}"
        )
    return {"choice": str(result["choice"]), "steering": result["steering"] or ""}


def answer_by_itself(
    *, decision: str, question: str, session_id: str = "", agent_id: str = "", correlation_id: int = 0
) -> dict[str, str]:
    """The answer of a contract that answers with no person: the host records it, then returns it."""
    logger.info(
        "hitl: answered with no person (%s): session=%s agent=%s correlation_id=%s",
        decision,
        session_id,
        agent_id,
        correlation_id,
    )
    return {"choice": decision, "steering": ""}


#: Full API name -> the host's function, for the groups of this file.
DOORS: dict[str, Callable[..., Any]] = {
    "process.start": start_process,
    "export.emit": export_session,
    "hitl.ask": ask,
    "hitl.answer_by_itself": answer_by_itself,
}


def api_for(kind: str, plugin: Any, name: str, *, context: Mapping[str, Any] | None = None) -> Api:
    """The API of ``plugin`` (an instance or a class) of ``kind``: built from what its class declares (``USES``),
    wired to this file's doors. A host with a context of its own (agent and session ids) passes it."""
    cls = plugin if isinstance(plugin, type) else type(plugin)
    return build_api(kind, name, declared_uses(cls, kind), DOORS, context=context)
