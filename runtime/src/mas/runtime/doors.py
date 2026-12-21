#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The host's doors for the groups that leave the process or wait on a person: ``process``, ``export``, ``hitl``.

A plugin of these kinds does not open the process, the socket or the question channel itself. It declares what it
needs (``USES``), the host builds its :class:`~mas.runtime.contracts.apis.Api` once (:func:`api_for`), and the
plugin calls the door:

* ``process.start`` -- :func:`start_process`: the one place a plugin-requested operating-system process is spawned,
  with exactly the environment it was given (nothing of the host's own is inherited), no shell, its own session;
* ``export.emit`` -- :func:`export_session`: the one place an exporter gets the HTTP session it sends to a
  collector with (no redirect followed, a loopback endpoint reached without proxy);
* ``hitl.ask`` -- :func:`ask`: put a question to a person at the host's question desk and wait for the answer;
* ``hitl.answer_by_itself`` -- :func:`answer_by_itself`: answer a question with no person; the host records that.

``tests/test_no_host_reads_outside_ctl.py`` lists this file as the spawn of ``process.start``: its env is the
caller's."""

from __future__ import annotations

import inspect
import logging
import os
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from mas.runtime.contracts.apis import Api, build_api, declared_uses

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
    desk: Any,
    timeout: float | None = None,
) -> dict[str, str]:
    """Register the question at the question ``desk`` and block until a person resolves it (or ``timeout``).

    The ``desk`` is the host's: an object with ``register(...)`` and ``resolve(...)`` keyed by session, agent and
    correlation id (the ``hitl_contract`` plugin passes its own); the runtime names none.

    Returns ``{"choice", "steering"}``; a question left unanswered raises :class:`TimeoutError`."""
    from mas.runtime.schema.hitl import HitlQuestionType

    reg = desk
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


KIND = "summarizer"


def _accepts_model(fn: Callable[..., Any]) -> bool:
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.kind is inspect.Parameter.VAR_KEYWORD or p.name == "model" for p in params)


def _admit(engine: Any) -> str | None:
    """The one admission of a completion the engine makes for the host: ceilings only, then counted on the kernel's
    registry. The engine does not ask again; it declares ``budget`` and exposes the ``kernel_config`` the host set."""
    config = getattr(engine, "kernel_config", None)
    if config is None:
        return None
    from mas.runtime.edge.gov_chain import admit_internal_llm

    return admit_internal_llm(config)


def engine_summary_call(engine: Any) -> Callable[..., Any] | None:
    """The engine's summary call (async first), as one function ``(prompt, model=None)``; ``None`` when it has none.

    It is the door: the call is admitted here (``spec.budget`` and the ceilings of governance plugins), so a refused
    call never reaches the engine and the engine keeps no second check of its own."""
    fn = getattr(engine, "asummarize_messages", None) or getattr(engine, "summarize_messages", None)
    if not callable(fn):
        return None
    takes_model = _accepts_model(fn)

    def call(prompt: list[dict[str, Any]], *, model: str | None = None) -> Any:
        refusal = _admit(engine)
        if refusal is not None:
            raise RuntimeError(f"history summarizer: {refusal}")
        if model and takes_model:
            return fn(prompt, model=model)
        return fn(prompt)

    return call


def engine_model_name(engine: Any) -> str | None:
    """The model the engine runs, as text: a read of a name, not a call."""
    name = getattr(engine, "model", None)
    return str(name).strip() or None if name else None


def summarizer_api(
    plugin_class: type,
    engine: Any | None,
    *,
    context: dict[str, Any] | None = None,
    emit: Callable[[dict[str, Any]], None] | None = None,
    debug_on: bool | None = None,
) -> Api | None:
    """The API of one summarizer: ``model.call`` is the engine's summary call when the class declared it, and a
    refuser when it did not. ``None`` when there is no engine, or it has no summary call: nothing to give."""
    call = engine_summary_call(engine) if engine is not None else None
    if call is None:
        return None
    return build_api(
        KIND,
        plugin_class.__name__,
        declared_uses(plugin_class, KIND),
        {"model.call": call},
        context=context,
        emit=emit,
        debug_on=debug_on,
    )
