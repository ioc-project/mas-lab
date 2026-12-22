#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from mas.library.standard.lib.observability.native.transform import (
    NativeObservabilityTransform,
    TransformContext,
)
from mas.library.telemetry.plugins.otel_plugin import OtelObservabilityPlugin
from mas.runtime.contracts.observability import TransitionEvent


class _DummyConverter:
    def __init__(self) -> None:
        self.processed: list[dict] = []
        self.graph_calls: list[tuple[dict, dict]] = []
        self.finish_count = 0
        self._app_name = "sample-app"

    def process_event(self, rec: dict) -> None:
        self.processed.append(rec)

    def emit_graph_span(self, topology: dict, **kwargs) -> None:
        self.graph_calls.append((topology, kwargs))

    def finish(self, *, emit_graph: bool | None = None) -> None:
        from mas.library.telemetry.conversion.topology import build_topology

        if self.processed and emit_graph is not False:
            self.emit_graph_span(build_topology(self.processed), app_name=self._app_name)
        self.finish_count += 1


def test_flush_emits_graph_span_from_projected_events(monkeypatch) -> None:
    records = [
        {
            "kind": "system_specification",
            "timestamp": 1.0,
            "agents": [{"id": "planner"}, {"id": "worker"}],
        },
        {
            "kind": "routing",
            "timestamp": 2.0,
            "source_agent_id": "planner",
            "target_agent_id": "worker",
            "call_id": "mas-1",
        },
    ]

    def fake_project_transition(*_args, **_kwargs):
        return records

    monkeypatch.setattr(
        "mas.library.telemetry.plugins.otel_plugin.project_transition",
        fake_project_transition,
    )

    plugin = OtelObservabilityPlugin(
        converter=_DummyConverter(),
        context=TransformContext(agent_id="planner", run_id="run-1"),
        mas_id="sample-app",
        session_id="session-1",
    )

    plugin.on_transition(
        TransitionEvent(
            contract_id="orchestrator",
            mealy_symbol="user_input",
            phase="event",
            agent_id="planner",
            run_id="run-1",
            boundary_kind="session",
        )
    )
    plugin.flush()

    dummy = plugin.converter
    assert dummy is not None
    assert dummy.processed == records
    assert dummy.finish_count == 1
    assert len(dummy.graph_calls) == 1

    topology, kwargs = dummy.graph_calls[0]
    assert set(topology["nodes"]) == {"planner", "worker"}
    assert kwargs["app_name"] == "sample-app"


def test_on_transition_forwards_event_session_id_and_task_id_to_project_transition() -> None:
    converter = _DummyConverter()
    plugin = OtelObservabilityPlugin(
        converter=converter,
        native_transform=NativeObservabilityTransform(),
        context=TransformContext(agent_id="planner", run_id="run-1"),
        mas_id="sample-app",
    )

    plugin.on_transition(
        TransitionEvent(
            contract_id="tool",
            mealy_symbol="TOOL_CALL",
            phase="start",
            agent_id="planner",
            run_id="run-1",
            session_id="live-session-id",
            task_id="live-task-id",
            correlation_id=1,
            boundary_kind="engine.io",
            attributes={"op": "TOOL_CALL", "tool_name": "lookup_schedule"},
        )
    )

    assert converter.processed, "expected at least one projected record"
    assert all(rec.get("session_id") == "live-session-id" for rec in converter.processed)
    assert all(rec.get("task_id") == "live-task-id" for rec in converter.processed)


def test_on_transition_falls_back_to_override_field_when_event_has_none() -> None:
    converter = _DummyConverter()
    plugin = OtelObservabilityPlugin(
        converter=converter,
        native_transform=NativeObservabilityTransform(),
        context=TransformContext(agent_id="planner", run_id="run-1"),
        mas_id="sample-app",
        session_id="override-session-id",
    )

    plugin.on_transition(
        TransitionEvent(
            contract_id="tool",
            mealy_symbol="TOOL_CALL",
            phase="start",
            agent_id="planner",
            run_id="run-1",
            correlation_id=1,
            boundary_kind="engine.io",
            attributes={"op": "TOOL_CALL", "tool_name": "lookup_schedule"},
        )
    )

    assert converter.processed
    assert all(rec.get("session_id") == "override-session-id" for rec in converter.processed)


def test_emit_is_silent_without_aliases_or_a_logger() -> None:
    from mas.runtime.schema.transport import MESSAGE_SENT, SOURCE_HOOK, TransportEvent
    from mas.runtime.transport.config import ProtocolTransportConfig, TransportObservabilityConfig
    from mas.runtime.transport.emit import bind_config, reset

    event = TransportEvent(
        kind=MESSAGE_SENT,
        protocol="a2a",
        side="client",
        correlation_key="k",
        source=SOURCE_HOOK,
        timestamp=1.0,
        attributes={"source": "a", "target": "b"},
    )
    bind_config(TransportObservabilityConfig(present=True, defaults=ProtocolTransportConfig(aliases="off")))
    plugin = OtelObservabilityPlugin(converter=None)
    try:
        plugin.emit(event)
    finally:
        plugin.close()
        reset()

    bind_config(TransportObservabilityConfig(present=True))
    plugin = OtelObservabilityPlugin(converter=_DummyConverter())
    try:
        plugin.emit(event)  # dummy has no _event_logger
    finally:
        plugin.close()
        reset()


def test_alias_table_is_loaded_from_the_classifier_registry(monkeypatch) -> None:
    from library_ioa.plugins.a2a.classifier import A2ATransportClassifier
    from mas.runtime.schema.transport import MESSAGE_SENT, SOURCE_HOOK, TransportEvent
    from mas.runtime.transport.config import TransportObservabilityConfig
    from mas.runtime.transport.emit import bind_config, reset

    class _Entry:
        urn = "mas.transport.classifier.a2a"

        def resolve(self):
            class _Resolved:
                def load_class(self):
                    return A2ATransportClassifier

            return _Resolved()

    class _Registry:
        def get_by_category(self, category: str):
            assert category == "transport_classifier"
            return [_Entry()]

    monkeypatch.setattr("mas.runtime.registry.get_registry", lambda: _Registry())
    bind_config(TransportObservabilityConfig(present=True))
    plugin = OtelObservabilityPlugin(converter=_DummyConverter())
    try:
        table = plugin._alias_table("a2a")
        assert table.events
        assert plugin._alias_table("a2a") is table
        plugin.emit(
            TransportEvent(
                kind=MESSAGE_SENT,
                protocol="a2a",
                side="client",
                correlation_key="k",
                source=SOURCE_HOOK,
                timestamp=1.0,
                attributes={"source": "a", "target": "b"},
            )
        )
    finally:
        plugin.close()
        reset()


def test_emit_writes_observe_sdk_alias() -> None:
    from mas.runtime.contracts.transport_classifier import Alias, AliasTable
    from mas.runtime.schema.transport import MESSAGE_SENT, SOURCE_HOOK, TransportEvent
    from mas.runtime.transport.config import TransportObservabilityConfig
    from mas.runtime.transport.emit import bind_config, reset

    class _Logger:
        def __init__(self) -> None:
            self.records: list = []

        def emit(self, rec: object) -> None:
            self.records.append(rec)

    class _Converter:
        def __init__(self) -> None:
            self._event_logger = _Logger()

        def finish(self, *, emit_graph: bool | None = None) -> None:
            del emit_graph

    bind_config(TransportObservabilityConfig(present=True))
    plugin = OtelObservabilityPlugin(converter=_Converter())
    plugin._alias_tables["example"] = AliasTable(
        events={
            MESSAGE_SENT: Alias(
                event="a2a.message.sent",
                attributes={"source": "source.agent", "target": "target.agent"},
            )
        }
    )
    try:
        plugin.emit(
            TransportEvent(
                kind=MESSAGE_SENT,
                protocol="example",
                side="client",
                correlation_key="k",
                source=SOURCE_HOOK,
                timestamp=1.0,
                mas_id="demo",
                attributes={"source": "planner", "target": "worker"},
            )
        )
        records = plugin.converter._event_logger.records
        assert records
        assert records[0].body == "a2a.message.sent"
        assert records[0].attributes["source.agent"] == "planner"
        assert records[0].attributes["target.agent"] == "worker"
    finally:
        plugin.close()
        reset()
