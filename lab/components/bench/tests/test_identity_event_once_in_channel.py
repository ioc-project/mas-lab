#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A lab run's identity event reaches the pipeline channel once, stamped with its scenario."""

from __future__ import annotations

from mas.lab.benchmark.pipeline.ui_bridge import forward_native_to_channel
from mas.library.standard.lib.identity import observe
from mas.runtime.boundary.obs.event_stream import EventStream, reset_event_stream, set_channel_emitter, set_event_stream


def test_identity_event_is_on_the_channel_once() -> None:
    seen: list[dict] = []

    class _Scenario(EventStream):  # what execute.py installs for each run
        def publish(self, event: dict) -> None:
            super().publish({**event, "scenario": "covered"})

    stream = _Scenario()
    stream.subscribe(forward_native_to_channel)
    token = set_event_stream(stream)
    set_channel_emitter(seen.append)
    try:
        observe.emit("identity.gate", actor="desk", outcome="ok")
    finally:
        set_channel_emitter(None)
        reset_event_stream(token)
    assert [e["kind"] for e in seen] == ["identity.gate"] and seen[0]["scenario"] == "covered"
