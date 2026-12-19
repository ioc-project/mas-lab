#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The agentbridge-stdio exposure: the kit, every protocol line, stdout safety, a closed pipe, a real child process."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import textwrap
import uuid

import pytest
from library_ioa.plugins.agentbridge_stdio.exposure import (
    DEFAULT_MAX_REQUEST_BYTES,
    DEFAULT_MAX_RESPONSE_BYTES,
    AgentbridgeStdioExposure,
    claimed_stdout,
)
from mas.testkit.contracts.agent_expose import AgentExposeConformance

ENDPOINT = {"protocol": "agentbridge-stdio", "usage": "listen"}
MANIFEST = {"metadata": {"name": "peer"}, "spec": {"description": "answers", "instructions": "SECRET"}}


class TestAgentbridgeStdioKit(AgentExposeConformance):
    plugin_class = AgentbridgeStdioExposure
    plugin_name = "agentbridge-stdio"


def echo(prompt, **kwargs):
    return {"text": f"echo:{prompt}", "context_id": kwargs.get("context_id")}


def app(handler=echo):
    return AgentbridgeStdioExposure().build_app(MANIFEST, handler)


def ask(the_app, *lines: object) -> list[dict]:
    data = b"".join((line if isinstance(line, bytes) else json.dumps(line).encode()) + b"\n" for line in lines)
    out = io.BytesIO()
    the_app.serve(io.BytesIO(data), out)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_snapshot_is_a_context_packet():
    (answer,) = ask(app(), {"cmd": "snapshot"})
    data = answer["data"]
    assert answer["ok"] is True
    assert str(uuid.UUID(data["id"])) == data["id"]
    assert data["source_agent"] == "peer"
    assert data["created_at"].endswith("Z")
    assert data["conversation"] == [] and data["artifacts"] == []
    assert data["code_context"] == {"files": [], "git_diff": None, "active_file": None, "project_root": None}


def test_inject_needs_an_object():
    good, bad, missing = ask(
        app(), {"cmd": "inject", "context": {"a": 1}}, {"cmd": "inject", "context": []}, {"cmd": "inject"}
    )
    assert good == {"ok": True}
    assert bad == missing == {"ok": False, "error": "inject needs a context object"}


def test_execute_answers_and_refuses_a_blank_prompt():
    ok, none, blank, number = ask(
        app(),
        {"cmd": "execute", "prompt": "hi"},
        {"cmd": "execute"},
        {"cmd": "execute", "prompt": "  "},
        {"cmd": "execute", "prompt": 3},
    )
    assert ok == {"ok": True, "data": "echo:hi"}
    assert none == blank == number == {"ok": False, "error": "execute needs a prompt"}


def test_context_id_is_the_conversation_and_default_is_one_per_process():
    seen = []

    def handler(prompt, **kwargs):
        seen.append(kwargs["context_id"])
        return "ok"

    ask(
        app(handler),
        {"cmd": "execute", "prompt": "a", "context_id": "c1"},
        {"cmd": "execute", "prompt": "b"},
        {"cmd": "execute", "prompt": "c"},
    )
    assert seen[0] == "c1" and seen[1] == seen[2] != "c1"
    first, second = ask(
        app(handler),
        {"cmd": "execute", "prompt": "x", "context_id": 5},
        {"cmd": "execute", "prompt": "x", "context_id": "own.a"},
    )
    assert first["ok"] is second["ok"] is False


def test_a_failing_agent_leaks_nothing_and_serving_goes_on():
    def handler(prompt, **kwargs):
        raise RuntimeError("DETAIL /private/path")

    failed, status = ask(app(handler), {"cmd": "execute", "prompt": "x"}, {"cmd": "snapshot"})
    assert failed == {"ok": False, "error": "the agent failed"}
    assert status["ok"] is True


def test_bad_lines_are_answered_and_the_loop_survives():
    long_cmd = "x" * 100
    answers = ask(
        app(),
        b"not json",
        b"",
        b"[]",
        {"cmd": long_cmd},
        b"\xff\xfe",
        b"[" * 100000,
        b"x" * (1024 * 1024 + 10),
        {"cmd": "snapshot"},
    )
    assert answers[0] == answers[1] == answers[4] == answers[5] == {"ok": False, "error": "request is not JSON"}
    assert answers[2] == {"ok": False, "error": "unknown cmd: 'None'"}
    assert answers[3] == {"ok": False, "error": f"unknown cmd: {('x' * 40)!r}"}
    assert answers[6] == {"ok": False, "error": "request line too long"}
    assert answers[7]["ok"] is True


def test_a_long_line_ending_the_input_is_dropped_too():
    out = io.BytesIO()
    app().serve(io.BytesIO(b"y" * (1024 * 1024 + 5)), out)
    assert json.loads(out.getvalue()) == {"ok": False, "error": "request line too long"}


def test_a_long_answer_is_cut_under_the_limit():
    (answer,) = ask(app(lambda prompt, **kw: "a" * 300_000), {"cmd": "execute", "prompt": "x"})
    assert answer["data"].endswith(" [truncated]")
    assert len(json.dumps(answer)) <= DEFAULT_MAX_RESPONSE_BYTES < 64 * 1024


def test_a_message_id_runs_once():
    calls = []

    def handler(prompt, **kwargs):
        calls.append(prompt)
        return prompt

    first, again = ask(
        app(handler),
        {"cmd": "execute", "prompt": "one", "message_id": "m"},
        {"cmd": "execute", "prompt": "two", "message_id": "m"},
    )
    assert first == again == {"ok": True, "data": "one"} and calls == ["one"]


def test_the_agent_may_answer_with_a_stream_or_a_string():
    assert ask(app(lambda p, **kw: ["a", "b"]), {"cmd": "execute", "prompt": "x"})[0]["data"] == "ab"
    assert ask(app(lambda p, **kw: "plain"), {"cmd": "execute", "prompt": "x"})[0]["data"] == "plain"


def test_a_closed_output_ends_serving_quietly():
    class Closed(io.BytesIO):
        def write(self, data):
            raise BrokenPipeError

    app().serve(io.BytesIO(b'{"cmd":"snapshot"}\n{"cmd":"snapshot"}\n'), Closed())


def test_end_of_input_ends_serving():
    out = io.BytesIO()
    app().serve(io.BytesIO(b""), out)
    assert out.getvalue() == b""


def test_the_card_names_the_agent_and_keeps_the_prompt_private():
    card = AgentbridgeStdioExposure().card_for(MANIFEST)
    assert card["name"] == "peer" and "SECRET" not in json.dumps(card)
    assert card["protocol"] == "agentbridge-generic-stdio"


@pytest.mark.parametrize("settings", AgentbridgeStdioExposure.bad_settings)
def test_bad_endpoints_are_refused(settings):
    with pytest.raises(ValueError):
        AgentbridgeStdioExposure(**settings)


def test_the_endpoint_may_use_the_legacy_expose_flag():
    AgentbridgeStdioExposure(endpoint={"protocol": "agentbridge-stdio", "expose": True})
    with pytest.raises(ValueError):
        AgentbridgeStdioExposure(endpoint={"protocol": "agentbridge-stdio"})


def test_serve_blocking_uses_the_given_streams():
    out = io.BytesIO()
    exposure = AgentbridgeStdioExposure(
        endpoint=ENDPOINT, stdin=io.BytesIO(b'{"cmd":"execute","prompt":"q"}\n'), stdout=out
    )
    exposure.serve_blocking(MANIFEST, echo)
    assert json.loads(out.getvalue()) == {"ok": True, "data": "echo:q"}


def test_serve_background_is_refused():
    with pytest.raises(RuntimeError, match="mas-ctl serve"):
        AgentbridgeStdioExposure().serve_background(MANIFEST, echo)


def test_a_print_while_serving_goes_to_stderr_not_to_the_protocol(tmp_path, monkeypatch):
    saved_out, saved_err = os.dup(1), os.dup(2)
    log, proto = tmp_path / "err.txt", tmp_path / "out.txt"
    err_fd = os.open(log, os.O_WRONLY | os.O_CREAT)
    out_fd = os.open(proto, os.O_WRONLY | os.O_CREAT)
    os.dup2(err_fd, 2)
    os.dup2(out_fd, 1)
    stdout = sys.stdout
    monkeypatch.setattr(
        sys, "stderr", open(2, "w", buffering=1, closefd=False)
    )  # pytest replaces it; a real run has fd 2
    try:
        with claimed_stdout() as stream:
            print("stray print")
            os.write(1, b"stray fd write\n")
            stream.write(b"protocol line\n")
            stream.flush()
        assert sys.stdout is stdout
    finally:
        os.dup2(saved_out, 1)
        os.dup2(saved_err, 2)
        for fd in (saved_out, saved_err, err_fd, out_fd):
            os.close(fd)
    assert proto.read_text() == "protocol line\n"
    assert "stray print" in log.read_text() and "stray fd write" in log.read_text()


CHILD = textwrap.dedent(
    """
    import sys
    from library_ioa.plugins.agentbridge_stdio.exposure import AgentbridgeStdioExposure

    def handler(prompt, **kwargs):
        print("noise from the agent")
        return {"text": "child:" + prompt + ":" + kwargs["context_id"]}

    manifest = {"metadata": {"name": "kid"}, "spec": {}}
    AgentbridgeStdioExposure().serve_blocking(manifest, handler)
    """
)


def test_a_child_process_serves_over_pipes():
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ},
    )
    lines = [b'{"cmd":"snapshot"}', b"garbage", b'{"cmd":"execute","prompt":"hello","context_id":"c9"}']
    out, err = child.communicate(b"\n".join(lines) + b"\n", timeout=60)
    answers = [json.loads(line) for line in out.splitlines()]
    assert child.returncode == 0
    assert answers[0]["data"]["source_agent"] == "kid"
    assert answers[1] == {"ok": False, "error": "request is not JSON"}
    assert answers[2] == {"ok": True, "data": "child:hello:c9"}
    assert len(answers) == 3 and b"noise from the agent" in err


def test_a_child_whose_caller_went_away_exits_quietly():
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    child.stdout.close()  # the caller closes its end of the output pipe
    child.stdin.write(b'{"cmd":"snapshot"}\n{"cmd":"snapshot"}\n')
    child.stdin.close()
    err = child.stderr.read()
    assert child.wait(timeout=60) == 0
    assert b"Traceback" not in err


def test_limit_defaults():
    exposure = AgentbridgeStdioExposure(endpoint=ENDPOINT)
    assert exposure.max_request_bytes == DEFAULT_MAX_REQUEST_BYTES == 1048576
    assert exposure.max_response_bytes == DEFAULT_MAX_RESPONSE_BYTES == 65535


def limited(**limits):
    return AgentbridgeStdioExposure(endpoint={**ENDPOINT, **limits}).build_app(MANIFEST, echo)


def test_a_smaller_request_limit_drops_the_line():
    answers = ask(limited(max_request_bytes=2048), b"x" * 5000, {"cmd": "snapshot"})
    assert answers[0] == {"ok": False, "error": "request line too long"}
    assert answers[1]["ok"] is True


def test_a_smaller_response_limit_cuts_the_answer():
    the_app = AgentbridgeStdioExposure(endpoint={**ENDPOINT, "max_response_bytes": 2048}).build_app(
        MANIFEST, lambda prompt, **kw: "a" * 10_000
    )
    (answer,) = ask(the_app, {"cmd": "execute", "prompt": "x"})
    assert answer["data"].endswith(" [truncated]")
    assert len(json.dumps(answer)) <= 2048


def _row_ok(row):
    from mas.ctl.validate import validate_data

    infra = {
        "apiVersion": "infra/v1",
        "kind": "Application",
        "metadata": {"name": "stdio"},
        "spec": {"endpoints": {"peer": row}},
    }
    return validate_data(infra, kind="infra", resolve_refs=False).ok


@pytest.mark.parametrize(
    "limits",
    [
        {"max_response_bytes": 65536},
        {"max_response_bytes": 1023},
        {"max_request_bytes": 1023},
        {"max_request_bytes": "big"},
    ],
)
def test_the_schema_refuses_a_bad_limit(limits):
    assert not _row_ok({**ENDPOINT, **limits})


def test_the_schema_accepts_the_limits():
    assert _row_ok({**ENDPOINT, "max_request_bytes": 1024, "max_response_bytes": 65535})
    assert _row_ok({"protocol": "slim", "max_response_bytes": 99999999})
