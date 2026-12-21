#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The state of a session as one value: canonical JSON that reads back as the same state, byte for byte.

``snapshot(session)`` is the host and the session in one document (the kernel's tables and ledger, the working
memory, the maps of the plugins, the status, the turn, the spec it runs) written with the canonical form of the wire
(``machines/wire.py``: keys sorted, no space, no ``NaN``, no integer beyond 2**53). ``restore(session, data)`` puts a
session back to it, and ``snapshot(session)`` then gives the same bytes. Two runs that did the same things give the same
bytes on any hash seed, so ``digest(session)`` is the hash of a state.

Nothing is added to a step and no file changes: this is read on demand (a test, a tool, a crash report), never by the
hot path. The checkpoint a store keeps (``Session.checkpoint``) is a different, older document and is unchanged.
"""

from __future__ import annotations

import json
from typing import Any

from mas.runtime.machines import wire
from mas.runtime.session.state import ManifestRef, Session, SessionStatus

FORMAT = 1


def value(session: Session) -> dict[str, Any]:
    """The state of ``session`` as plain data (dicts, lists, strings, numbers), in nothing the session can change."""

    ref = session.manifest_ref
    return {
        "format": FORMAT,
        "session_id": session.session_id,
        "status": session.status.value,
        "pause_reason": session.pause_reason,
        "backtrack_count": session.backtrack_count,
        "spec_revision": session.spec_revision,
        "turn": int(getattr(session.controller, "_turn", 0)),
        "manifest": {"content": ref.content, "content_hash": ref.content_hash} if ref is not None else None,
        "kernel": session.instance.snapshot(),
        "working_memory": session.working_memory.export_session(session.session_id),
        "system_plugins": session._system_plugin_snapshot(),
        "maps": session._maps_snapshot(),
    }


def snapshot(session: Session) -> bytes:
    """The canonical bytes of the state of ``session``."""
    return wire.dumps(value(session))


def digest(session: Session) -> str:
    """The hash of the state of ``session``."""
    return wire.digest(value(session))


def restore(session: Session, data: bytes | str | dict[str, Any]) -> None:
    """Put ``session`` back to a state written by :func:`snapshot` (or its :func:`value`).

    The maps are decoded first, so a state that does not decode changes nothing; a state of another session, or of a
    format this version does not read, is refused.
    """
    state = data if isinstance(data, dict) else json.loads(data)
    if state.get("format") != FORMAT:
        raise ValueError(f"this state is format {state.get('format')!r}; this version reads format {FORMAT}")
    if state["session_id"] != session.session_id:
        raise ValueError(f"this state is of session {state['session_id']!r}, not {session.session_id!r}")
    apply_maps = session._prepare_maps(state.get("maps"), in_process=False)
    status = SessionStatus(state["status"])
    session.instance.load_checkpoint(state["kernel"])
    apply_maps()
    session.working_memory.restore_session(session.session_id, state["working_memory"])
    restore_turn = getattr(session.controller, "restore_turn", None)
    if callable(restore_turn):
        restore_turn(int(state["turn"]))
    session.status, session.pause_reason = status, state["pause_reason"]
    session.backtrack_count, session.spec_revision = state["backtrack_count"], state["spec_revision"]
    manifest = state["manifest"]
    session.manifest_ref = ManifestRef.from_content(manifest["content"]) if manifest else None
    if manifest and session.spec_log is not None:
        session.spec_log.restore_manifest(session.session_id, manifest["content"], int(state["spec_revision"]))
    session._restore_system_plugins(state.get("system_plugins"))
