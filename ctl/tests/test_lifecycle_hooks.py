#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Lifecycle hooks: ordering, failure policy, timeout, idempotence, secrets, selection, validation, wiring."""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.hooks import (
    AGENT_CLOSED,
    AGENT_FAILED,
    AGENT_OPENED,
    EVENTS,
    RUN_ENDED,
    RUN_FAILED,
    RUN_STARTED,
    HookError,
    lifecycle_session,
)
from mas.ctl.hooks.bindings import build_run_binding
from mas.ctl.infra.bind import BindError, bind_flavour
from mas.ctl.session.exposure import expose_agent, start_hosted_exposures
from mas.ctl.validate import validate_data
from mas.runtime.registry import register_plugin, unregister_plugin
from mas.runtime.secrets import SecretRef

CANARY = "canary-secret-value-7f3a"
CALLS: list[tuple[str, str, str]] = []  # (hook id, event, agent id or "")
BUILT: list[str] = []
ALL = frozenset(EVENTS)


class FakeHook:
    kind = "fake"
    events = ALL
    PARAMS_SCHEMA = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "token": {"x-secret": True},
            "name": {"type": "string"},
            "raise_on": {"type": "string"},
            "sleep_on": {"type": "string"},
            "leak_log": {"type": "boolean"},
            "need_description": {"type": "boolean"},
            "explode_check": {"type": "boolean"},
        },
    }

    def __init__(self) -> None:
        BUILT.append("fake")

    def check(self, run: Any, params: Any) -> list[str]:
        if params.get("explode_check"):
            raise ValueError(CANARY)
        return (
            ["MAS field metadata.description is required"]
            if params.get("need_description") and not run.description
            else []
        )

    def on(self, event: str, ctx: Any) -> None:
        p = ctx.params
        CALLS.append((ctx.hook_id, event, ctx.binding.agent_id if ctx.binding else ""))
        if p.get("sleep_on") == event:
            time.sleep(2)
        if p.get("raise_on") == event:
            secret = ctx.reveal(p["token"]) if "token" in p else "boom"
            raise ValueError(f"backend said {secret}")
        if p.get("leak_log"):
            ctx.log.warning("token is %s", ctx.reveal(p["token"]))
            ctx.log.error("failed", exc_info=ValueError(CANARY))


class BackgroundHook(FakeHook):
    kind = "background"
    blocking = False


class TwoStepHook(FakeHook):
    """A hook with a second step: it hears ``commit`` or ``abort`` after ``on`` of an opening event."""

    kind = "two-step"

    def commit(self, event: str, ctx: Any) -> None:
        CALLS.append((ctx.hook_id, "commit:" + event, ""))
        if ctx.params.get("raise_on") == "commit":
            raise ValueError(CANARY)

    def abort(self, event: str, ctx: Any) -> None:
        CALLS.append((ctx.hook_id, "abort:" + event, ""))


class Peek(FakeHook):
    seen: list[bool] = []

    def on(self, event: str, ctx: Any) -> None:
        self.seen.append(ctx.blocking)


class RunOnlyHook:
    kind = "run-only"
    events = frozenset({RUN_STARTED, RUN_ENDED})
    PARAMS_SCHEMA: dict[str, Any] = {"type": "object"}

    def check(self, run: Any, params: Any) -> list[str]:
        return []

    def on(self, event: str, ctx: Any) -> None:
        CALLS.append((ctx.hook_id, event, ""))


SEEN: list[Any] = []


class SpyHook(FakeHook):
    def on(self, event: str, ctx: Any) -> None:
        SEEN.append((event, ctx.binding, ctx.run, ctx.bindings, dict(ctx.host_env)))


@pytest.fixture(autouse=True)
def fakes():
    CALLS.clear()
    BUILT.clear()
    SEEN.clear()
    register_plugin("mas.lifecycle_hook.spy", SpyHook, shortcuts=["spy"], attributes={"plugin_type": "lifecycle_hook"})
    register_plugin(
        "mas.lifecycle_hook.fake", FakeHook, shortcuts=["fake"], attributes={"plugin_type": "lifecycle_hook"}
    )
    register_plugin(
        "mas.lifecycle_hook.bg", BackgroundHook, shortcuts=["bg"], attributes={"plugin_type": "lifecycle_hook"}
    )
    register_plugin(
        "mas.lifecycle_hook.two", TwoStepHook, shortcuts=["two"], attributes={"plugin_type": "lifecycle_hook"}
    )
    register_plugin(
        "mas.lifecycle_hook.run_only", RunOnlyHook, shortcuts=["run-only"], attributes={"plugin_type": "lifecycle_hook"}
    )
    yield
    unregister_plugin("mas.lifecycle_hook.spy")
    unregister_plugin("mas.lifecycle_hook.fake")
    unregister_plugin("mas.lifecycle_hook.bg")
    unregister_plugin("mas.lifecycle_hook.two")
    unregister_plugin("mas.lifecycle_hook.run_only")


def _row(hook_id: str, plugin: str = "fake", **extra: Any) -> dict[str, Any]:
    params = extra.pop("params", {})
    return {"id": hook_id, "plugin": plugin, "params": params, **extra}


def _session(*rows: dict[str, Any], agents: tuple[str, ...] = ("a", "b"), **kw: Any):
    infra = ResolvedInfra(hooks={r["id"]: r for r in rows}, active_hooks=list(rows))
    kw.setdefault("reveal", lambda ref: CANARY)
    kw.setdefault("host_env", {})
    session = lifecycle_session(infra, agent_ids=agents, **kw)
    assert session is not None
    return session


def _events(hook_id: str | None = None) -> list[tuple[str, ...]]:
    return [(i, e, a) for i, e, a in CALLS if hook_id in (None, i)]


# -- order ------------------------------------------------------------------------------------------------------


def test_open_runs_in_row_order_and_close_in_reverse() -> None:
    s = _session(_row("one"), _row("two"), _row("three"))
    s.opened("a")
    s.run_started()
    s.run_ended()
    s.closed("a")
    assert CALLS == [
        ("one", AGENT_OPENED, "a"),
        ("two", AGENT_OPENED, "a"),
        ("three", AGENT_OPENED, "a"),
        ("one", RUN_STARTED, ""),
        ("two", RUN_STARTED, ""),
        ("three", RUN_STARTED, ""),
        ("three", RUN_ENDED, ""),
        ("two", RUN_ENDED, ""),
        ("one", RUN_ENDED, ""),
        ("three", AGENT_CLOSED, "a"),
        ("two", AGENT_CLOSED, "a"),
        ("one", AGENT_CLOSED, "a"),
    ]


def test_a_disabled_row_never_runs_and_a_close_without_an_open_does_nothing() -> None:
    s = _session(_row("one", enabled=False), _row("two"))
    s.closed("a")
    s.opened("a")
    assert CALLS == [("two", AGENT_OPENED, "a")]


# -- events and capabilities -----------------------------------------------------------------------------------


def test_a_hook_is_called_only_for_events_it_supports_and_a_row_narrows_them() -> None:
    s = _session(_row("run", "run-only"), _row("narrow", events=[RUN_STARTED]), _row("all"))
    s.opened("a")
    s.run_started()
    assert _events("run") == [("run", RUN_STARTED, "")]
    assert _events("narrow") == [("narrow", RUN_STARTED, "")]
    assert [e for _, e, _ in _events("all")] == [AGENT_OPENED, RUN_STARTED]


# -- failure policy --------------------------------------------------------------------------------------------


def test_on_error_log_continues_and_on_error_fail_aborts_the_open() -> None:
    s = _session(
        _row("one"),
        _row("bad", params={"raise_on": AGENT_OPENED}),
        _row("three"),
    )
    s.opened("a")  # default policy: log
    assert [i for i, *_ in CALLS] == ["one", "bad", "three"]
    CALLS.clear()
    s = _session(_row("one"), _row("bad", on_error="fail", params={"raise_on": AGENT_OPENED}), _row("three"))
    with pytest.raises(HookError, match="'bad' failed on agent.opened"):
        s.opened("a")
    assert [i for i, *_ in CALLS] == ["one", "bad"]  # the third never opened


def test_a_close_runs_for_every_hook_whose_open_ran_even_when_the_open_failed() -> None:
    s = _session(_row("one"), _row("bad", on_error="fail", params={"raise_on": AGENT_OPENED}), _row("three"))
    with pytest.raises(HookError):
        s.opened("a")
    CALLS.clear()
    s.closed("a")
    assert [i for i, *_ in CALLS] == ["bad", "one"]  # reverse; "three" never opened, so it is not closed


def test_a_failing_close_never_stops_the_other_closes_even_on_fail() -> None:
    s = _session(_row("one"), _row("bad", on_error="fail", params={"raise_on": AGENT_CLOSED}))
    s.opened("a")
    CALLS.clear()
    s.closed("a")
    assert [i for i, *_ in CALLS] == ["bad", "one"]


def test_a_missing_plugin_follows_the_row_policy() -> None:
    s = _session(_row("ghost", "nope", on_error="fail"))
    with pytest.raises(HookError, match="not installed"):
        s.opened("a")
    _session(_row("ghost", "nope")).opened("a")


# -- timeout ---------------------------------------------------------------------------------------------------


def test_a_slow_hook_is_cut_off_and_follows_the_policy() -> None:
    s = _session(_row("slow", on_error="fail", timeout_s=0.05, params={"sleep_on": AGENT_OPENED}), _row("next"))
    start = time.monotonic()
    with pytest.raises(HookError, match="timed out"):
        s.opened("a")
    assert time.monotonic() - start < 1.5
    s = _session(_row("slow", timeout_s=0.05, params={"sleep_on": AGENT_OPENED}), _row("next"))
    s.opened("a")
    assert [i for i, *_ in CALLS][-2:] == ["slow", "next"]


# -- blocking and not ------------------------------------------------------------------------------------------


def test_a_non_blocking_row_returns_at_once_and_its_events_still_run_in_order() -> None:
    slow = {"sleep_on": AGENT_OPENED}
    s = _session(_row("bg", blocking=False, timeout_s=5, params=slow))
    start = time.monotonic()
    s.opened("a")
    s.closed("a")
    assert time.monotonic() - start < 1.0  # neither call waited for the 2 s open
    assert _events("bg") == [] or _events("bg") == [("bg", AGENT_OPENED, "a")]
    s.drain(10)
    assert _events("bg") == [("bg", AGENT_OPENED, "a"), ("bg", AGENT_CLOSED, "a")]


def test_a_failure_of_a_non_blocking_hook_is_only_logged_and_leaks_nothing(caplog: pytest.LogCaptureFixture) -> None:
    s = _session(_row("bg", blocking=False, on_error="fail", params={"raise_on": AGENT_OPENED, "token": object()}))
    with caplog.at_level("WARNING"):
        s.opened("a")  # does not raise: nobody waits for it
        s.drain(10)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "failed on agent.opened (ValueError)" in text and CANARY not in text


def test_the_plugin_says_whether_it_blocks_and_a_row_may_say_otherwise() -> None:
    slow = {"sleep_on": AGENT_OPENED}
    s = _session(_row("a", plugin="bg", timeout_s=5, params=slow))  # the plugin is non-blocking
    start = time.monotonic()
    s.opened("a")
    assert time.monotonic() - start < 1.0
    s.drain(10)
    s = _session(_row("b", plugin="bg", blocking=True, timeout_s=5, params=slow))  # the row makes it wait
    start = time.monotonic()
    s.opened("a")
    assert time.monotonic() - start >= 1.5


def test_drain_gives_up_at_its_bound_and_says_so(caplog: pytest.LogCaptureFixture) -> None:
    s = _session(_row("bg", blocking=False, timeout_s=5, params={"sleep_on": AGENT_OPENED}))
    s.opened("a")
    with caplog.at_level("WARNING"):
        s.drain(0.05)
    assert "still had calls queued at exit" in "\n".join(r.getMessage() for r in caplog.records)
    s.drain(10)


def test_close_open_closes_what_was_opened_and_not_closed_last_first() -> None:
    s = _session(_row("one"), _row("two"))
    s.run_started()
    s.opened("a")
    s.opened("b")
    s.closed("a")
    CALLS.clear()
    s.close_open()
    assert set(CALLS) == {
        ("one", AGENT_CLOSED, "b"),
        ("two", AGENT_CLOSED, "b"),
        ("one", RUN_ENDED, ""),
        ("two", RUN_ENDED, ""),
    }
    CALLS.clear()
    s.close_open()
    assert CALLS == []  # a second call has nothing left to close


def test_a_term_signal_closes_open_hooks_drains_then_hands_on_to_the_old_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signal as _signal

    from mas.ctl.hooks import runner

    s = _session(_row("bg", blocking=False), _row("fake"))
    s.opened("a")
    seen: list[int] = []
    monkeypatch.setattr(runner, "_previous_handlers", {int(_signal.SIGTERM): lambda signum, frame: seen.append(signum)})
    runner._on_signal(int(_signal.SIGTERM), None)
    assert ("fake", AGENT_CLOSED, "a") in CALLS and ("bg", AGENT_CLOSED, "a") in CALLS
    assert seen == [int(_signal.SIGTERM)]


def test_validate_refuses_on_error_fail_for_a_hook_that_does_not_block() -> None:
    bad = {"id": "a", "plugin": "bg", "on_error": "fail"}
    result = validate_data(_infra_doc(bad), kind="infra", strict=True, resolve_refs=False)
    assert not result.ok and any("cannot stop anything" in i.message for i in result.issues)
    forced = {"id": "a", "plugin": "bg", "on_error": "fail", "blocking": True}
    assert validate_data(_infra_doc(forced), kind="infra", strict=True, resolve_refs=False).ok
    wrong = {"id": "a", "plugin": "fake", "blocking": "no"}
    assert not validate_data(_infra_doc(wrong), kind="infra", strict=True, resolve_refs=False).ok


# -- idempotence -----------------------------------------------------------------------------------------------


def test_a_repeated_event_for_the_same_scope_runs_once() -> None:
    s = _session(_row("one"))
    s.opened("a")
    s.opened("a")
    s.run_started()
    s.run_started()
    s.run_ended()
    s.run_ended()
    s.closed("a")
    s.closed("a")
    assert [e for _, e, _ in CALLS] == [AGENT_OPENED, RUN_STARTED, RUN_ENDED, AGENT_CLOSED]


# -- secrets ---------------------------------------------------------------------------------------------------


def test_a_hook_that_raises_leaks_no_text_or_secret(caplog: pytest.LogCaptureFixture) -> None:
    params = {"token": SecretRef("t"), "raise_on": AGENT_OPENED}
    s = _session(_row("bad", on_error="fail", params=params))
    with caplog.at_level(logging.DEBUG), pytest.raises(HookError) as raised:
        s.opened("a")
    assert CANARY not in str(raised.value) and "backend said" not in str(raised.value)
    assert "ValueError" in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    assert CANARY not in caplog.text and "Traceback" not in caplog.text
    s = _session(_row("bad", params=params))
    with caplog.at_level(logging.DEBUG):
        s.opened("a")
    assert CANARY not in caplog.text and all(r.exc_info is None for r in caplog.records)


def test_the_logger_a_hook_gets_masks_revealed_values_and_drops_tracebacks(caplog: pytest.LogCaptureFixture) -> None:
    s = _session(_row("chatty", params={"token": SecretRef("t"), "leak_log": True}))
    with caplog.at_level(logging.DEBUG):
        s.opened("a")
    assert "token is ***" in caplog.text
    assert CANARY not in caplog.text and all(r.exc_info is None for r in caplog.records)


def test_a_hook_sees_the_given_host_env_and_never_the_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_PROCESS_VAR", "x")
    _session(_row("s", "spy"), host_env={"PATH": "/bin"}).opened("a")
    assert SEEN[0][4] == {"PATH": "/bin"}


# -- bindings --------------------------------------------------------------------------------------------------

MAS = {
    "metadata": {"name": "demo", "version": "1.2.3", "description": "d"},
    "spec": {
        "workflow": {"entry": "a"},
        "agency": {"agents": [{"id": "a"}, {"id": "b"}]},
    },
}


def test_bindings_come_from_the_mas_the_application_rows_and_the_chain() -> None:
    chain = [{"row": "node", "type": "slim", "params": {"identity": "acme/lab/svc"}}]
    infra = ResolvedInfra(
        applications={
            "a": {"protocol": "a2a", "url": "http://h:1/a", "did": "did:key:z6Mk"},
            "b": {"protocol": "mcp", "url": "http://h:2/mcp"},
        },
        agent_chains={"a": chain, "b": [{"row": "web", "type": "http", "params": {"url": "http://h"}}]},
    )
    run = build_run_binding(infra, mas_config=MAS, manifests={"b": {"spec": {}}})
    a, b = run.agents
    assert (run.name, run.version, run.description, run.entry_agent) == ("demo", "1.2.3", "d", "a")
    assert (a.a2a_url, a.mcp_url, a.did, a.name) == ("http://h:1/a", None, "did:key:z6Mk", "demo")
    assert (b.a2a_url, b.mcp_url, b.address) == (None, "http://h:2/mcp", None)
    pytest.importorskip("library_ioa")
    assert a.address == "acme/lab/svc/a"


def test_an_exposure_event_carries_the_bound_url_and_the_card() -> None:
    s = _session(_row("s", "spy"), mas_config=MAS)
    s.opened("a", url="http://127.0.0.1:9", card={"name": "demo"})
    s.run_started()
    (_, binding, run, bindings, _), (_, none, run2, _, _) = SEEN
    assert (binding.a2a_url, binding.card) == ("http://127.0.0.1:9", {"name": "demo"}) and bindings == run.agents
    assert none is None and run2.agents[0].a2a_url == "http://127.0.0.1:9"


# -- selection by the Flavour ----------------------------------------------------------------------------------


def _infra_rows() -> ResolvedInfra:
    rows = {r["id"]: r for r in (_row("one"), _row("two", enabled=False), _row("three"))}
    return ResolvedInfra(hooks=rows)


def test_no_bind_hooks_means_every_enabled_row_in_order() -> None:
    assert [r["id"] for r in bind_flavour(_infra_rows(), {}, agent_ids=[]).active_hooks] == ["one", "three"]


def test_bind_hooks_selects_and_orders_rows_and_refuses_an_unknown_id() -> None:
    bound = bind_flavour(_infra_rows(), {"bind": {"hooks": ["three", "one", "two"]}}, agent_ids=[])
    assert [r["id"] for r in bound.active_hooks] == ["three", "one"]  # a disabled row stays off
    with pytest.raises(BindError, match="bind.hooks names 'zzz'"):
        bind_flavour(_infra_rows(), {"bind": {"hooks": ["zzz"]}}, agent_ids=[])


# -- no rows, nothing imported ---------------------------------------------------------------------------------


def test_no_hook_rows_means_no_hook_code_is_imported(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("mas.ctl.hooks.runner", "mas.ctl.hooks.bindings"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    assert lifecycle_session(None) is None
    assert lifecycle_session(ResolvedInfra()) is None
    assert lifecycle_session(ResolvedInfra(hooks={"one": _row("one")})) is None  # a row nothing bound is not active
    assert "mas.ctl.hooks.runner" not in sys.modules and "mas.ctl.hooks.bindings" not in sys.modules
    assert BUILT == []
    _session(_row("one"))
    assert BUILT == []  # a plugin is built at its first event, not before


# -- validate --------------------------------------------------------------------------------------------------


def _infra_doc(*rows: dict) -> dict:
    return {"apiVersion": "infra/v1", "kind": "LifecycleHook", "metadata": {"name": "h"}, "spec": {"hooks": list(rows)}}


@pytest.mark.parametrize(
    ("rows", "expect"),
    [
        ([{"id": "a", "plugin": "nope"}], "unknown hook plugin"),
        ([{"id": "a", "plugin": "fake", "params": {"name": 3}}], "params $.name"),
        ([{"id": "a", "plugin": "fake", "params": {"token": "plain"}}], "must be a SecretRef"),
        ([{"id": "a", "plugin": "fake", "params": {"password": "plain"}}], "password"),
        ([{"id": "a", "plugin": "fake"}] * 2, "duplicate hook id"),
        ([{"id": "a", "plugin": "run-only", "events": [AGENT_OPENED]}], "does not support agent.opened"),
    ],
)
def test_validate_refuses_a_bad_hook_row(rows: list, expect: str) -> None:
    result = validate_data(_infra_doc(*rows), kind="infra", strict=True, resolve_refs=False)
    assert not result.ok and any(expect in issue.message for issue in result.issues)


def test_validate_accepts_a_good_row_with_a_secret_ref() -> None:
    row = {"id": "a", "plugin": "fake", "events": [RUN_STARTED], "params": {"token": {"secret": "tok"}}}
    assert validate_data(_infra_doc(row), kind="infra", strict=True, resolve_refs=False).ok


# -- exposure wiring -------------------------------------------------------------------------------------------


def _registry_creating(exposure: Any) -> Any:
    """The real registry, except that an ``agent_expose`` is the given fake."""
    from mas.runtime.registry import get_registry

    real = get_registry()
    return SimpleNamespace(
        create=lambda *a, **k: exposure,
        register_type=real.register_type,
        resolve_by_type=real.resolve_by_type,
        entries_of_type=real.entries_of_type,
        entries_named=real.entries_named,
    )


def _bg_exposure(card: Any = None):
    handle = MagicMock()
    handle.host, handle.port = "127.0.0.1", 9001
    handle.server = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True))
    exposure = MagicMock()
    exposure.serve_background.return_value = handle
    exposure.card_for.return_value = card
    return exposure, handle


def test_a_background_exposure_fires_opened_when_it_listens_and_closed_when_closed() -> None:
    exposure, handle = _bg_exposure({"name": "solo"})
    endpoint = {"protocol": "a2a", "usage": "deploy", "url": "http://127.0.0.1:9001"}
    session = _session(_row("one"), _row("two"), agents=("solo",))
    with patch("mas.runtime.registry.get_registry", return_value=_registry_creating(exposure)):
        with patch("mas.ctl.session.exposure._wait_listening"):
            started = start_hosted_exposures(
                {"solo": SimpleNamespace(driver=SimpleNamespace())},
                {"solo": endpoint},
                hosted_agent_ids=["solo"],
                manifests={"solo": {"metadata": {"name": "solo"}}},
                lifecycle=session,
            )
    assert [e for _, e, _ in CALLS] == [AGENT_OPENED] * 2
    assert session.run.agents[0].card == {"name": "solo"}
    started[0].close()
    assert [(i, e) for i, e, _ in CALLS][2:] == [("two", AGENT_CLOSED), ("one", AGENT_CLOSED)]
    handle.close.assert_called_once()


def test_a_failing_open_closes_the_listener_and_the_hooks_already_opened() -> None:
    exposure, handle = _bg_exposure()
    endpoint = {"protocol": "a2a", "usage": "deploy", "url": "http://127.0.0.1:9001"}
    session = _session(_row("one"), _row("bad", on_error="fail", params={"raise_on": AGENT_OPENED}), agents=("solo",))
    with patch("mas.runtime.registry.get_registry", return_value=_registry_creating(exposure)):
        with patch("mas.ctl.session.exposure._wait_listening"):
            with pytest.raises(HookError):
                start_hosted_exposures(
                    {"solo": SimpleNamespace(driver=SimpleNamespace())},
                    {"solo": endpoint},
                    hosted_agent_ids=["solo"],
                    lifecycle=session,
                )
    handle.close.assert_called_once()
    assert [(i, e) for i, e, _ in CALLS][2:] == [("bad", AGENT_CLOSED), ("one", AGENT_CLOSED)]


def test_a_blocking_exposure_opens_before_it_binds_and_closes_after() -> None:
    exposure = MagicMock()
    exposure.serve_blocking.side_effect = lambda *a: CALLS.append(("serve", "listening", ""))
    endpoint = {"protocol": "a2a", "usage": "deploy", "url": "http://127.0.0.1:9005"}
    session = _session(_row("one"), agents=("qa-agent",))
    with patch("mas.runtime.registry.get_registry", return_value=_registry_creating(exposure)):
        expose_agent(
            SimpleNamespace(driver=SimpleNamespace()),
            {"metadata": {"name": "qa-agent"}},
            endpoint,
            blocking=True,
            lifecycle=session,
        )
    assert CALLS == [
        ("one", AGENT_OPENED, "qa-agent"),
        ("serve", "listening", ""),
        ("one", AGENT_CLOSED, "qa-agent"),
    ]


def test_a_failing_blocking_open_stops_serve_before_it_listens() -> None:
    exposure = MagicMock()
    endpoint = {"protocol": "a2a", "usage": "deploy", "url": "http://127.0.0.1:9005"}
    session = _session(_row("bad", on_error="fail", params={"raise_on": AGENT_OPENED}), agents=("qa-agent",))
    with patch("mas.runtime.registry.get_registry", return_value=_registry_creating(exposure)):
        with pytest.raises(HookError):
            expose_agent(
                SimpleNamespace(driver=SimpleNamespace()),
                {"metadata": {"name": "qa-agent"}},
                endpoint,
                blocking=True,
                lifecycle=session,
            )
    exposure.serve_blocking.assert_not_called()


# -- run-mas ---------------------------------------------------------------------------------------------------

AGENT = {
    "apiVersion": "mas/v1",
    "kind": "Agent",
    "metadata": {"name": "solo"},
    "spec": {"description": "t", "models": [{"model": "gpt-4o-mini"}]},
}
RUN_MAS = {
    "apiVersion": "mas/v1",
    "kind": "MAS",
    "metadata": {"name": "demo", "version": "1.2.3"},
    "spec": {"workflow": {"entry": "solo"}, "agency": {"agents": [{"id": "solo", "ref": "agent.yaml"}]}},
}


def _project(tmp_path: Path, *rows: dict) -> Path:
    (tmp_path / "agent.yaml").write_text(yaml.safe_dump(AGENT), encoding="utf-8")
    (tmp_path / "mas.yaml").write_text(yaml.safe_dump(RUN_MAS), encoding="utf-8")
    (tmp_path / "hooks.yaml").write_text(yaml.safe_dump(_infra_doc(*rows)), encoding="utf-8")
    return tmp_path


def _run_mas(root: Path) -> int:
    from mas.ctl.executor.run_mas import execute_run_mas
    from mas.ctl.session.engine_factory import EngineSelection
    from mas.runtime.engine.simulated import SimulatedEngine

    def selection(*_a, **_k) -> EngineSelection:
        return EngineSelection(engine=SimulatedEngine(llm_next_step=lambda _c: "STOP", stop_text="hi"), mode="injected")

    with patch("mas.ctl.session.bootstrap.build_engine", side_effect=selection):
        return execute_run_mas(
            root / "mas.yaml",
            prompt="hi",
            single_turn=True,
            auto_hitl=True,
            infra_refs=[str(root / "hooks.yaml")],
        )


def test_run_mas_fires_run_started_and_run_ended(tmp_path: Path) -> None:
    root = _project(tmp_path, _row("one"), _row("two"))
    assert _run_mas(root) == 0
    assert [(i, e) for i, e, _ in CALLS] == [
        ("one", RUN_STARTED),
        ("two", RUN_STARTED),
        ("two", RUN_ENDED),
        ("one", RUN_ENDED),
    ]


def test_run_mas_commits_the_run_once_it_has_started(tmp_path: Path) -> None:
    root = _project(tmp_path, _row("one", "two"))
    assert _run_mas(root) == 0
    assert [e for _, e, _ in CALLS] == [RUN_STARTED, "commit:run.started", RUN_ENDED]


def test_a_background_exposure_commits_once_it_listens() -> None:
    exposure, handle = _bg_exposure({"name": "solo"})
    endpoint = {"protocol": "a2a", "usage": "deploy", "url": "http://127.0.0.1:9001"}
    session = _session(_row("one", "two"), agents=("solo",))
    with patch("mas.runtime.registry.get_registry", return_value=_registry_creating(exposure)):
        with patch("mas.ctl.session.exposure._wait_listening"):
            start_hosted_exposures(
                {"solo": SimpleNamespace(driver=SimpleNamespace())},
                {"solo": endpoint},
                hosted_agent_ids=["solo"],
                lifecycle=session,
            )
    assert [e for _, e, _ in CALLS] == [AGENT_OPENED, "commit:agent.opened"]


def test_a_successful_run_never_says_it_failed(tmp_path: Path) -> None:
    root = _project(tmp_path, _row("one"))
    assert _run_mas(root) == 0
    assert RUN_FAILED not in [e for _, e, _ in CALLS]


def test_run_mas_stops_when_a_fail_hook_cannot_start_the_run(tmp_path: Path) -> None:
    root = _project(tmp_path, _row("one"), _row("bad", on_error="fail", params={"raise_on": RUN_STARTED}))
    assert _run_mas(root) == 1
    assert [(i, e) for i, e, _ in CALLS] == [
        ("one", RUN_STARTED),
        ("bad", RUN_STARTED),
        ("one", RUN_FAILED),
        ("bad", RUN_FAILED),
        ("bad", RUN_ENDED),
        ("one", RUN_ENDED),
    ]


# -- the card reaches the hook on every entry point -----------------------------------------------------------


def test_a_hook_sees_the_card_for_a_background_and_a_blocking_exposure() -> None:
    card = {"name": "solo"}
    endpoint = {"protocol": "a2a", "usage": "deploy", "url": "http://127.0.0.1:9001"}
    exposure, _ = _bg_exposure(card)
    exposure.serve_blocking.side_effect = lambda *a: None
    for blocking in (False, True):  # chat, tui and run-mas bind in the background; serve blocks
        SEEN.clear()
        session = _session(_row("s", "spy"), agents=("solo",))
        with patch("mas.runtime.registry.get_registry", return_value=_registry_creating(exposure)):
            with patch("mas.ctl.session.exposure._wait_listening"):
                handle = expose_agent(
                    SimpleNamespace(driver=SimpleNamespace()),
                    {"metadata": {"name": "solo"}},
                    endpoint,
                    blocking=blocking,
                    lifecycle=session,
                )
        assert SEEN[0][0] == AGENT_OPENED and SEEN[0][1].card == card
        if handle is not None:
            handle.close()


def test_run_mas_exposure_passes_the_card(tmp_path: Path) -> None:
    from mas.ctl.session.exposure import start_materialized_exposures

    exposure, _ = _bg_exposure({"name": "solo"})
    instance = SimpleNamespace(driver=SimpleNamespace())
    endpoint = {"protocol": "a2a", "usage": "listen", "url": "http://127.0.0.1:9001"}
    materialized = SimpleNamespace(
        compose=SimpleNamespace(resolved_infra=SimpleNamespace(applications={"solo": endpoint}), bind=None),
        materialized=SimpleNamespace(instances={"solo": instance}),
    )
    session = _session(_row("s", "spy"), agents=("solo",))
    with patch("mas.runtime.registry.get_registry", return_value=_registry_creating(exposure)):
        with patch("mas.ctl.session.exposure._wait_listening"):
            start_materialized_exposures(materialized, entry_id="solo", lifecycle=session)
    assert SEEN[0][1].card == {"name": "solo"}


def test_an_application_row_may_carry_a_did() -> None:
    doc = {
        "apiVersion": "infra/v1",
        "kind": "Application",
        "metadata": {"name": "apps"},
        "spec": {"endpoints": {"a": {"protocol": "a2a", "url": "http://h:1", "did": "did:key:z6Mk"}}},
    }
    assert validate_data(doc, kind="infra", strict=True, resolve_refs=False).ok
    doc["spec"]["endpoints"]["a"]["did"] = 3
    assert not validate_data(doc, kind="infra", strict=True, resolve_refs=False).ok


def test_serve_with_a_loop_fires_the_lifecycle_events(tmp_path: Path) -> None:
    from mas.ctl.cli.commands import serve as serve_cmd

    exposure = MagicMock()
    exposure.card_for.return_value = {"name": "solo"}
    exposure.serve_blocking.side_effect = lambda *a: CALLS.append(("serve", "listening", ""))
    host = SimpleNamespace(loop=MagicMock(), shell=object(), close=lambda: None, recorder=None)
    infra = ResolvedInfra(hooks={"one": _row("one")}, active_hooks=[_row("one", "spy")])
    endpoint = {"protocol": "a2a", "usage": "deploy", "url": "http://127.0.0.1:9005"}
    session = SimpleNamespace(manifest_dir=tmp_path, original_cwd=tmp_path)
    with (
        patch.object(serve_cmd, "loop_from_spec", return_value=host),
        patch.object(serve_cmd, "setup_observability", return_value=None),
        patch("mas.runtime.registry.get_registry", return_value=_registry_creating(exposure)),
    ):
        serve_cmd._serve_with_loop(
            {"metadata": {"name": "solo"}},
            endpoint,
            session=session,
            flavour_spec={},
            obs_config=None,
            replaced=False,
            infra=infra,
            agent_id="solo",
        )
    assert [e for e, *_ in SEEN] == [AGENT_OPENED, AGENT_CLOSED]
    assert SEEN[0][1].agent_id == "solo" and SEEN[0][1].card == {"name": "solo"}


# -- fit of the MAS (check) ------------------------------------------------------------------------------------


def _fit(*rows: dict[str, Any], mas: dict | None = None) -> list[str]:
    from mas.ctl.validate.lifecycle_hook import collect_hook_fit_issues

    infra = ResolvedInfra(hooks={r["id"]: r for r in rows}, active_hooks=list(rows))
    return [issue.message for issue in collect_hook_fit_issues(mas or MAS, infra)]


def test_check_reports_each_problem_with_the_hook_id() -> None:
    bare = {"metadata": {"name": "m"}, "spec": {"workflow": {"entry": "a"}, "agency": {"agents": [{"id": "a"}]}}}
    rows = (
        _row("dir", params={"need_description": True}),
        _row("quiet"),
        _row("dir2", params={"need_description": True}),
    )
    assert _fit(*rows, mas=bare) == [
        "hook 'dir': MAS field metadata.description is required",
        "hook 'dir2': MAS field metadata.description is required",
    ]
    assert _fit(*rows) == []  # the MAS has a description


def test_check_failure_names_the_error_type_only_and_unknown_plugins_are_skipped() -> None:
    out = _fit(_row("boom", params={"explode_check": True}), _row("ghost", "nope"))
    assert out == ["hook 'boom': check failed (ValueError)"]
    assert CANARY not in out[0]


def test_run_mas_refuses_a_mas_a_hook_finds_unfit(tmp_path: Path) -> None:
    root = _project(tmp_path, _row("dir", params={"need_description": True}))
    assert _run_mas(root) == 1
    assert CALLS == []  # nothing started


def test_validate_command_reports_an_unfit_mas(tmp_path: Path) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.validate import validate_cmd
    from mas.ctl.infra.resolve import resolve_infra_refs

    def run(root: Path) -> Any:  # the workspace's infra refs are the project's hook file
        with patch(
            "mas.ctl.infra.resolve.resolve_infra_refs",
            lambda _refs, **_kw: resolve_infra_refs([str(root / "hooks.yaml")]),
        ):
            return CliRunner().invoke(validate_cmd, [str(root / "mas.yaml"), "--no-resolve-refs"])

    result = run(_project(tmp_path, _row("dir", params={"need_description": True})))
    assert result.exit_code == 1 and "hook 'dir': MAS field metadata.description is required" in result.output
    fine = tmp_path / "fine"
    fine.mkdir()
    ok = run(_project(fine, _row("dir")))
    assert "MAS field" not in ok.output


# -- which agents a row fires for, and the failure events -------------------------------------------------------


def test_a_row_fires_only_for_the_agents_it_names_by_id_or_glob_and_closes_only_those() -> None:
    s = _session(
        _row("only-a", where={"agent_id": ["a"]}),
        _row("glob", where={"agent_id": "w-*"}),
        _row("all"),
        agents=("a", "b", "w-1", "w-2"),
    )
    for agent in ("a", "b", "w-1"):
        s.opened(agent)
    s.run_started()  # a run event ignores the filter
    s.close_open()
    opened = {(h, a) for h, e, a in CALLS if e == AGENT_OPENED}
    assert opened == {
        ("only-a", "a"), ("all", "a"), ("all", "b"), ("glob", "w-1"), ("all", "w-1"),
    }  # fmt: skip
    assert {(h, a) for h, e, a in CALLS if e == AGENT_CLOSED} == opened
    # a run event carries no agent attribute, so a row that filters on one does not fire for it
    assert {h for h, e, _ in CALLS if e == RUN_STARTED} == {"all"}


def test_where_tests_any_attribute_of_the_event() -> None:
    from mas.ctl.hooks import Binding, RunBinding
    from mas.ctl.hooks.runner import attribute, selects

    card = {"name": "chair", "capabilities": {"streaming": True}, "skills": [{"id": "s"}]}
    binding = Binding(agent_id="x1", a2a_url="http://h:1/a", did="did:key:z6Mk1", card=card)
    run = RunBinding(name="desk", version="2", entry_agent="x1")
    ok = lambda where, b=binding: selects({"where": where}, run, b)  # noqa: E731
    assert ok({}) and selects({}, run, None)
    assert ok({"agent_id": "x?"}) and ok({"agent_id": ["other", "x1"]}) and not ok({"agent_id": ["other", "x2*"]})
    assert ok({"did": "did:key:*", "run.name": "desk"}) and not ok({"did": "did:key:*", "run.name": "other"})  # and
    assert ok({"card.name": "chair", "card.capabilities.streaming": "true"})
    assert not ok({"card.skills": "*"}) and not ok({"card.nothing.here": "*"})  # lists and absent paths: no match
    assert not ok({"mcp_url": "*"}) and not ok({"address": "*"})  # an attribute the agent has not: no match
    assert selects({"where": {"run.entry_agent": "x1"}}, run, None)  # a run event carries the run attributes
    assert not selects({"where": {"did": "*"}}, run, None)  # and no agent ones
    assert attribute(run, binding, "unknown") is None


def test_failure_events_are_told_once_and_a_hook_failing_on_them_stops_nothing() -> None:
    s = _session(
        _row("one"),
        _row("bad", on_error="fail", params={"raise_on": AGENT_FAILED}),
        _row("only-b", where={"agent_id": ["b"]}),
    )
    s.agent_failed("a")
    s.agent_failed("a")
    s.run_failed()
    assert [(h, e, a) for h, e, a in CALLS] == [
        ("one", AGENT_FAILED, "a"),
        ("bad", AGENT_FAILED, "a"),
        ("one", RUN_FAILED, ""),
        ("bad", RUN_FAILED, ""),
    ]


def test_validate_refuses_an_agent_filter_on_a_row_that_listens_to_no_agent_event() -> None:
    run_only = {"id": "a", "plugin": "run-only", "where": {"agent_id": "x"}}
    result = validate_data(_infra_doc(run_only), kind="infra", strict=True, resolve_refs=False)
    assert not result.ok and any("listens to no agent.* event" in i.message for i in result.issues)
    fine = {"id": "a", "plugin": "fake", "where": {"agent_id": ["x"]}, "events": [AGENT_OPENED]}
    on_run = {"id": "a", "plugin": "run-only", "where": {"run.name": "desk"}}
    assert validate_data(
        _infra_doc(on_run), kind="infra", strict=True, resolve_refs=False
    ).ok  # a run attribute is fine
    assert validate_data(_infra_doc(fine), kind="infra", strict=True, resolve_refs=False).ok
    for bad in ({}, {"agent_id": []}, {"nonsense": "x"}, {"agent_id": 3}):
        row = {"id": "a", "plugin": "fake", "where": bad}
        assert not validate_data(_infra_doc(row), kind="infra", strict=True, resolve_refs=False).ok, bad


def test_validate_reports_an_agent_name_that_no_agent_of_the_mas_matches(tmp_path: Path) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.validate import validate_cmd
    from mas.ctl.infra.resolve import resolve_infra_refs

    root = _project(tmp_path, _row("dir", where={"agent_id": ["solo", "ghost-*"]}))
    with patch(
        "mas.ctl.infra.resolve.resolve_infra_refs",
        lambda _refs, **_kw: resolve_infra_refs([str(root / "hooks.yaml")]),
    ):
        result = CliRunner().invoke(validate_cmd, [str(root / "mas.yaml"), "--no-resolve-refs"])
    assert result.exit_code == 1 and "where.agent_id: 'ghost-*' matches no agent of this MAS" in result.output
    assert "'solo' matches no agent" not in result.output


def test_a_blocking_exposure_that_dies_says_agent_failed_but_a_ctrl_c_does_not() -> None:
    endpoint = {"protocol": "a2a", "usage": "deploy", "url": "http://127.0.0.1:9005"}
    for error, failed in (
        (OSError("port in use"), True),
        (SystemExit(1), True),  # uvicorn exits 1 when it cannot bind
        (SystemExit(0), False),
        (KeyboardInterrupt(), False),
    ):
        CALLS.clear()
        exposure = MagicMock()
        exposure.serve_blocking.side_effect = error
        session = _session(_row("one"), agents=("qa-agent",))
        with patch("mas.runtime.registry.get_registry", return_value=_registry_creating(exposure)):
            with pytest.raises(type(error)):
                expose_agent(
                    SimpleNamespace(driver=SimpleNamespace()),
                    {"metadata": {"name": "qa-agent"}},
                    endpoint,
                    blocking=True,
                    lifecycle=session,
                )
        events = [e for _, e, _ in CALLS]
        assert (AGENT_FAILED in events) is failed
        assert events[-1] == AGENT_CLOSED  # a close still follows the open


def test_a_background_listener_that_never_comes_up_says_agent_failed() -> None:
    exposure, handle = _bg_exposure()
    endpoint = {"protocol": "a2a", "usage": "deploy", "url": "http://127.0.0.1:9001"}
    session = _session(_row("one"), agents=("solo",))
    with patch("mas.runtime.registry.get_registry", return_value=_registry_creating(exposure)):
        with patch("mas.ctl.session.exposure._wait_listening", side_effect=RuntimeError("no listener")):
            with pytest.raises(RuntimeError):
                start_hosted_exposures(
                    {"solo": SimpleNamespace(driver=SimpleNamespace())},
                    {"solo": endpoint},
                    hosted_agent_ids=["solo"],
                    lifecycle=session,
                )
    assert CALLS == [("one", AGENT_FAILED, "solo")]
    handle.close.assert_called_once()


def test_the_reference_documents_every_event_and_attribute() -> None:
    from mas.ctl.hooks import AGENT_ATTRIBUTES, EVENTS, RUN_ATTRIBUTES

    text = (Path(__file__).resolve().parents[2] / "docs" / "references" / "lifecycle-hooks.md").read_text()
    missing = [name for name in (*EVENTS, *AGENT_ATTRIBUTES, *RUN_ATTRIBUTES, "card.<path>") if f"`{name}`" not in text]
    assert not missing, f"docs/references/lifecycle-hooks.md does not document: {missing}"


# -- commit and abort ---------------------------------------------------------------------------------------------


def test_commit_follows_the_hooks_of_an_opening_event_that_all_passed() -> None:
    s = _session(_row("one", "two"), _row("plain"), _row("two2", "two"))
    s.opened("a")
    assert [c[1] for c in CALLS] == [AGENT_OPENED] * 3  # nothing is committed until the agent is really open
    s.commit_opened("a")
    assert CALLS == [
        ("one", AGENT_OPENED, "a"),
        ("plain", AGENT_OPENED, "a"),
        ("two2", AGENT_OPENED, "a"),
        ("one", "commit:agent.opened", ""),  # `plain` has no commit and is not called for it
        ("two2", "commit:agent.opened", ""),
    ]
    CALLS.clear()
    s.run_started()
    s.commit_opened()
    s.run_ended()
    s.closed("a")
    assert not [c for c in CALLS if c[1].startswith(("commit", "abort")) and "run.ended" in c[1]]
    assert [c[1] for c in CALLS if c[0] == "one"] == [RUN_STARTED, "commit:run.started", RUN_ENDED, AGENT_CLOSED]


def test_abort_goes_to_the_hooks_asked_and_to_the_one_that_failed_when_a_later_hook_stops_the_start() -> None:
    s = _session(
        _row("one", "two"), _row("bad", "two", on_error="fail", params={"raise_on": AGENT_OPENED}), _row("three")
    )
    with pytest.raises(HookError, match="'bad' failed on agent.opened"):
        s.opened("a")
    assert CALLS == [
        ("one", AGENT_OPENED, "a"),
        ("bad", AGENT_OPENED, "a"),
        ("bad", "abort:agent.opened", ""),
        ("one", "abort:agent.opened", ""),
    ]


def test_a_hook_that_failed_but_whose_row_says_log_is_aborted_not_committed() -> None:
    s = _session(_row("one", "two"), _row("bad", "two", params={"raise_on": AGENT_OPENED}))
    s.opened("a")
    s.commit_opened("a")
    assert [c[1] for c in CALLS if c[0] == "bad"] == [AGENT_OPENED, "abort:agent.opened"]
    assert [c[1] for c in CALLS if c[0] == "one"] == [AGENT_OPENED, "commit:agent.opened"]


def test_a_failing_commit_is_only_logged_and_a_non_blocking_hook_hears_neither(
    caplog: pytest.LogCaptureFixture,
) -> None:
    s = _session(_row("one", "two", params={"raise_on": "commit"}), _row("bg", "two", blocking=False))
    with caplog.at_level(logging.WARNING):
        s.opened("a")
        s.commit_opened("a")
        s.drain()
    assert "'one' failed on agent.opened (ValueError)" in caplog.text and CANARY not in caplog.text
    assert [c[1] for c in CALLS if c[0] == "bg"] == [AGENT_OPENED]
    assert [c[1] for c in CALLS if c[0] == "one"] == [AGENT_OPENED, "commit:agent.opened"]


def test_a_close_and_a_failure_event_never_commit_or_abort() -> None:
    s = _session(_row("one", "two", on_error="fail", params={"raise_on": AGENT_FAILED}))
    s.agent_failed("a")
    s.run_failed()
    assert [c[1] for c in CALLS] == [AGENT_FAILED, RUN_FAILED]


def test_the_context_says_whether_the_row_blocks() -> None:
    seen: list[bool] = []
    Peek.seen = seen
    register_plugin("mas.lifecycle_hook.peek", Peek, shortcuts=["peek"], attributes={"plugin_type": "lifecycle_hook"})
    try:
        s = _session(_row("a", "peek"), _row("b", "peek", blocking=False))
        s.run_started()
        s.drain()
    finally:
        unregister_plugin("mas.lifecycle_hook.peek")
    assert sorted(seen) == [False, True]


def test_a_failure_or_a_close_before_the_commit_aborts_the_hooks_still_waiting() -> None:
    for end in (lambda s: s.agent_failed("a"), lambda s: s.closed("a"), lambda s: s.abort_opened("a")):
        CALLS.clear()
        s = _session(_row("one", "two"))
        s.opened("a")
        end(s)
        s.commit_opened("a")  # too late: it was settled once
        assert [c[1] for c in CALLS if c[0] == "one"][:2] == [AGENT_OPENED, "abort:agent.opened"]
        assert "commit:agent.opened" not in [c[1] for c in CALLS]
    CALLS.clear()
    s = _session(_row("one", "two"))
    s.run_started()
    s.run_failed()
    s.run_ended()
    assert [c[1] for c in CALLS] == [RUN_STARTED, "abort:run.started", RUN_FAILED, RUN_ENDED]


def test_a_blocking_listener_commits_when_the_port_answers_and_a_bind_failure_aborts() -> None:
    from mas.ctl.session import exposure as mod

    session = _session(_row("one", "two"), agents=("solo",))
    session.opened("solo")
    with patch.object(mod, "_wait_listening") as waited:
        mod._commit_when_listening(session, "solo", SimpleNamespace(host="127.0.0.1", port=9))
        for _ in range(100):
            if any("commit" in c[1] for c in CALLS):
                break
            time.sleep(0.02)
    assert waited.called and [c[1] for c in CALLS] == [AGENT_OPENED, "commit:agent.opened"]
    CALLS.clear()
    session = _session(_row("one", "two"), agents=("solo",))
    session.opened("solo")
    with patch.object(mod, "_wait_listening", side_effect=RuntimeError("never")):
        mod._commit_when_listening(session, "solo", SimpleNamespace(host="127.0.0.1", port=9))
        time.sleep(0.1)
    session.agent_failed("solo")  # the bind failed
    session.closed("solo")
    assert [c[1] for c in CALLS] == [AGENT_OPENED, "abort:agent.opened", AGENT_FAILED, AGENT_CLOSED]
    CALLS.clear()
    session = _session(_row("one", "two"), agents=("solo",))
    session.opened("solo")
    mod._commit_when_listening(session, "solo", SimpleNamespace())  # no address to probe: committed at once
    assert [c[1] for c in CALLS] == [AGENT_OPENED, "commit:agent.opened"]
