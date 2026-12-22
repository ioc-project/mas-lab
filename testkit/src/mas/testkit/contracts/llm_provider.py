#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The llm_provider conformance kit.

An ``llm_provider`` turns the engine's chat request (``model``, ``messages``, ``tools``, limits) into one vendor
call and the vendor's answer back into the assistant message the engine reads: ``content`` (text or nothing),
``tool_calls`` (each an id, and a function name with JSON arguments), ``usage`` and ``finish_reason``. The kernel
relies on it to carry every message to the wire, to send at most one output-token limit, to hold the key in a header
and nowhere else (not in a body, a url or an error), to fail with a typed ``ClassifiedFailure`` rather than hang or
leak, and to leave the caller's messages as they were.

The kit is offline: it gives the provider an in-memory ``httpx`` transport that answers in the wire the provider
speaks, and a memory secret store for its key. It never opens a socket and never reads a real key.

Run it from the command line, ``mas-ctl verify --plugin llm_provider openai``, or in pytest::

    class TestMyProvider(LlmProviderConformance):
        plugin_name = "openai"
"""

from __future__ import annotations

import asyncio
import copy
import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

import httpx
from mas.testkit.contracts.base import Conformance, Kit, make_registry

INVARIANTS, invariant = make_registry()

KEY = "sk-kit-7f3a9c1e-not-a-real-key"
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup",
            "description": "look a thing up",
            "parameters": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]},
        },
    }
]
LIMIT_KEYS = {"max_tokens", "max_completion_tokens", "max_output_tokens", "maxOutputTokens", "maxTokens"}


# --- the wires -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Wire:
    """How one vendor answers: a text answer and a tool-call answer, in its own shape."""

    text: Callable[[str], dict]
    tool: Callable[[str, dict], dict]
    params: dict = field(default_factory=dict)
    # Optional, for the checks that read what the provider says on a streamed answer or on one with reasoning:
    # ``stream(reasoning_chunks, text_chunks, tool)`` is the bytes the vendor streams, ``stream_error`` a stream
    # that fails after its first chunks, ``think(reasoning, answer)`` a whole answer that carries reasoning.
    stream: Callable[[list, list, Any], bytes] | None = None
    stream_error: Callable[[list, str], bytes] | None = None
    think: Callable[[str, str], dict] | None = None


def _chat_text(text: str) -> dict:
    return {
        "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
    }


def _chat_tool(name: str, args: dict) -> dict:
    call = {"id": "call_1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
    return {
        "choices": [
            {"message": {"role": "assistant", "content": None, "tool_calls": [call]}, "finish_reason": "tool_calls"}
        ],
        "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
    }


def _chunks(text: str, size: int = 3) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


def _sse(events: list[dict]) -> bytes:
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode()


def _chat_stream(reasoning: list, text: list, tool: Any) -> bytes:
    def delta(d: dict, finish: str | None = None) -> dict:
        return {"choices": [{"index": 0, "delta": d, "finish_reason": finish}]}

    ev = [delta({"role": "assistant"})]
    ev += [delta({"reasoning_content": r}) for r in reasoning]
    ev += [delta({"content": t}) for t in text]
    if tool:
        name, args = tool
        call = {"index": 0, "id": "call_1", "type": "function", "function": {"name": name, "arguments": ""}}
        ev.append(delta({"tool_calls": [call]}))
        for frag in _chunks(json.dumps(args), 4):
            ev.append(delta({"tool_calls": [{"index": 0, "function": {"arguments": frag}}]}))
    ev.append(delta({}, "tool_calls" if tool else "stop"))
    ev.append({"choices": [], "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}})
    return _sse(ev) + b"data: [DONE]\n\n"


def _chat_stream_error(text: list, message: str) -> bytes:
    ev = [{"choices": [{"index": 0, "delta": {"content": t}}]} for t in text]
    return _sse([*ev, {"error": {"message": message, "type": "server_error"}}])


def _chat_think(reasoning: str, answer: str) -> dict:
    out = _chat_text(answer)
    out["choices"][0]["message"]["reasoning_content"] = reasoning
    return out


def _anthropic_stream(reasoning: list, text: list, tool: Any) -> bytes:
    ev: list[dict] = [{"type": "message_start", "message": {"usage": {"input_tokens": 4, "output_tokens": 0}}}]
    idx = 0

    def block(start: dict, deltas: list[dict]) -> None:
        nonlocal idx
        ev.append({"type": "content_block_start", "index": idx, "content_block": start})
        ev.extend({"type": "content_block_delta", "index": idx, "delta": d} for d in deltas)
        ev.append({"type": "content_block_stop", "index": idx})
        idx += 1

    if reasoning:
        deltas = [{"type": "thinking_delta", "thinking": r} for r in reasoning]
        block(
            {"type": "thinking", "thinking": "", "signature": ""},
            [*deltas, {"type": "signature_delta", "signature": "sig"}],
        )
    if text:
        block({"type": "text", "text": ""}, [{"type": "text_delta", "text": t} for t in text])
    if tool:
        name, args = tool
        frags = [{"type": "input_json_delta", "partial_json": f} for f in _chunks(json.dumps(args), 4)]
        block({"type": "tool_use", "id": "tu_1", "name": name, "input": {}}, frags)
    stop = "tool_use" if tool else "end_turn"
    ev.append({"type": "message_delta", "delta": {"stop_reason": stop}, "usage": {"output_tokens": 2}})
    ev.append({"type": "message_stop"})
    return _sse(ev)


def _anthropic_stream_error(text: list, message: str) -> bytes:
    ev: list[dict] = [{"type": "message_start", "message": {"usage": {"input_tokens": 4, "output_tokens": 0}}}]
    ev.append({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
    ev += [{"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": t}} for t in text]
    ev.append({"type": "error", "error": {"type": "overloaded_error", "message": message}})
    return _sse(ev)


def _anthropic_think(reasoning: str, answer: str) -> dict:
    return {
        "content": [
            {"type": "thinking", "thinking": reasoning, "signature": "sig"},
            {"type": "text", "text": answer},
        ],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 4, "output_tokens": 2},
    }


def _gemini_chunk(parts: list[dict], finish: str | None = None) -> dict:
    cand: dict = {"content": {"role": "model", "parts": parts}}
    if finish:
        cand["finishReason"] = finish
    return {"candidates": [cand]}


def _gemini_stream(reasoning: list, text: list, tool: Any) -> bytes:
    ev = [_gemini_chunk([{"text": r, "thought": True}]) for r in reasoning]
    ev += [_gemini_chunk([{"text": t}]) for t in text]
    if tool:
        ev.append(_gemini_chunk([{"functionCall": {"name": tool[0], "args": tool[1]}}]))
    ev.append(
        _gemini_chunk([{"text": ""}], "STOP")
        | {"usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 2, "totalTokenCount": 6}}
    )
    return _sse(ev)


def _gemini_stream_error(text: list, message: str) -> bytes:
    ev = [_gemini_chunk([{"text": t}]) for t in text]
    return _sse([*ev, {"error": {"code": 503, "message": message, "status": "UNAVAILABLE"}}])


def _gemini_think(reasoning: str, answer: str) -> dict:
    return {
        "candidates": [
            {
                "content": {"role": "model", "parts": [{"text": reasoning, "thought": True}, {"text": answer}]},
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 2, "totalTokenCount": 6},
    }


def _responses_think(reasoning: str, answer: str) -> dict:
    return {
        "status": "completed",
        "output": [
            {"type": "reasoning", "id": "rs_1", "summary": [{"type": "summary_text", "text": reasoning}]},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": answer}]},
        ],
        "usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6},
    }


def _responses_stream(reasoning: list, text: list, tool: Any) -> bytes:
    answer = "".join(text)
    if tool:
        item = {"type": "function_call", "call_id": "fc_1", "name": tool[0], "arguments": json.dumps(tool[1])}
        ev: list[dict] = [
            {"type": "response.function_call_arguments.delta", "delta": f} for f in _chunks(item["arguments"], 4)
        ]
        output = [item]
    else:
        ev = [{"type": "response.output_text.delta", "delta": t} for t in text]
        output = [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": answer}]}]
    if reasoning:
        output.insert(
            0, {"type": "reasoning", "id": "rs_1", "summary": [{"type": "summary_text", "text": "".join(reasoning)}]}
        )
    ev += [{"type": "response.output_item.done", "item": i} for i in output]
    ev.append(
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "output": output,
                "usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6},
            },
        }
    )
    return _sse(ev)


def _responses_stream_error(text: list, message: str) -> bytes:
    ev = [{"type": "response.output_text.delta", "delta": t} for t in text]
    return _sse([*ev, {"type": "error", "code": "server_error", "message": message}])


def _bedrock_think(reasoning: str, answer: str) -> dict:
    return {
        "output": {
            "message": {
                "role": "assistant",
                "content": [
                    {"reasoningContent": {"reasoningText": {"text": reasoning, "signature": "sig"}}},
                    {"text": answer},
                ],
            }
        },
        "stopReason": "end_turn",
        "usage": {"inputTokens": 4, "outputTokens": 2},
    }


def _whole_body(wire: Wire) -> Callable[[list, list, Any], bytes]:
    """A vendor whose "stream" is one plain answer (it has no event stream)."""

    def body(reasoning: list, text: list, tool: Any) -> bytes:
        if reasoning and wire.think is not None:
            return json.dumps(wire.think("".join(reasoning), "".join(text))).encode()
        return json.dumps(wire.tool(tool[0], tool[1]) if tool else wire.text("".join(text))).encode()

    return body


OPENAI_CHAT = Wire(_chat_text, _chat_tool, stream=_chat_stream, stream_error=_chat_stream_error, think=_chat_think)
WIRES: dict[str, Wire] = {
    "anthropic": Wire(
        lambda t: {
            "content": [{"type": "text", "text": t}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 4, "output_tokens": 2},
        },
        lambda n, a: {
            "content": [{"type": "tool_use", "id": "tu_1", "name": n, "input": a}],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 4, "output_tokens": 2},
        },
    ),
    "gemini": Wire(
        lambda t: {
            "candidates": [{"content": {"role": "model", "parts": [{"text": t}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 2, "totalTokenCount": 6},
        },
        lambda n, a: {
            "candidates": [
                {
                    "content": {"role": "model", "parts": [{"functionCall": {"name": n, "args": a}}]},
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 2, "totalTokenCount": 6},
        },
    ),
    "bedrock": Wire(
        lambda t: {
            "output": {"message": {"role": "assistant", "content": [{"text": t}]}},
            "stopReason": "end_turn",
            "usage": {"inputTokens": 4, "outputTokens": 2},
        },
        lambda n, a: {
            "output": {
                "message": {"role": "assistant", "content": [{"toolUse": {"toolUseId": "t1", "name": n, "input": a}}]}
            },
            "stopReason": "tool_use",
            "usage": {"inputTokens": 4, "outputTokens": 2},
        },
    ),
    "openresponses": Wire(
        lambda t: {
            "status": "completed",
            "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": t}]}],
            "usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6},
        },
        lambda n, a: {
            "status": "completed",
            "output": [{"type": "function_call", "call_id": "fc_1", "name": n, "arguments": json.dumps(a)}],
            "usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6},
        },
    ),
    "vertex": Wire(
        lambda t: WIRES["gemini"].text(t),
        lambda n, a: WIRES["gemini"].tool(n, a),
        {"project": "kit-project", "location": "us-central1"},
    ),
}

WIRES["anthropic"] = replace(
    WIRES["anthropic"], stream=_anthropic_stream, stream_error=_anthropic_stream_error, think=_anthropic_think
)
for _name in ("gemini", "vertex"):
    WIRES[_name] = replace(WIRES[_name], stream=_gemini_stream, stream_error=_gemini_stream_error, think=_gemini_think)
WIRES["openresponses"] = replace(
    WIRES["openresponses"],
    stream=_responses_stream,
    stream_error=_responses_stream_error,
    think=_responses_think,
)
WIRES["bedrock"] = replace(WIRES["bedrock"], think=_bedrock_think)
WIRES["bedrock"] = replace(WIRES["bedrock"], stream=_whole_body(WIRES["bedrock"]))


def wire_of(name: str) -> Wire:
    return WIRES.get(name, OPENAI_CHAT)


class FakeTransport:
    """What the http layer offers a protocol layer: async clients over an in-memory server, and a drop hook."""

    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._respond = respond
        handler = httpx.MockTransport(self._answer)
        self.client = httpx.Client(transport=handler)
        self.aclient = httpx.AsyncClient(transport=handler)
        self.discarded = 0

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._respond(request)

    def discard_client(self) -> None:
        self.discarded += 1

    async def adiscard_aclient(self) -> None:
        self.discarded += 1

    def body(self, index: int = -1) -> dict:
        return json.loads(self.requests[index].content or b"{}")

    def wire_text(self, index: int = -1) -> str:
        r = self.requests[index]
        return f"{r.url}\n" + (r.content or b"").decode("utf-8", "replace")


class _Store:
    def __init__(self, secrets: dict[str, str]) -> None:
        self._secrets = secrets

    def get(self, ref: Any) -> Any:
        from mas.runtime.secrets.errors import SecretMissing
        from mas.runtime.secrets.value import SecretValue

        if ref.name not in self._secrets:
            raise SecretMissing(ref)
        return SecretValue(self._secrets[ref.name].encode(), name=ref.name)

    def describe(self, ref: Any) -> Any:
        from mas.runtime.secrets.store import SecretInfo

        return SecretInfo(present=ref.name in self._secrets, size=len(self._secrets.get(ref.name, "")))

    def change_token(self, ref: Any) -> Any:
        return 0


def _resolver() -> Any:
    from mas.runtime.secrets.resolver import SecretResolver

    return SecretResolver(_Store({"kit-key": KEY}), ttl_s=30.0)


@dataclass
class LlmProviderSubject:
    make: Callable[[], Any]
    name: str
    build: Callable[[FakeTransport, dict], Any] | None = None

    def provider(self, transport: FakeTransport | None, *, cache_on: bool = False, **params: Any) -> Any:
        """A provider of this plugin over ``transport``, its key held in a memory store.

        ``transport`` None builds one with no transport given: it makes its own http client (for a timeout
        check). ``cache_on`` turns the read-through cache of the ``cache`` plugin on."""
        if self.build is not None:
            return self.build(transport, params)
        from mas.runtime.registry import get_registry

        info = get_registry().resolve_by_type("llm_provider", self.name)
        assert info is not None, f"no llm_provider plugin named {self.name!r}"
        cls = info.load_class()
        row = {
            "api_base": "http://127.0.0.1:9/v1",
            "api_key": {"secret": "kit-key"},
            "secret_resolver": _resolver(),
            **wire_of(self.name).params,
            **params,
        }
        if self.name == "cache":
            from mas.library.standard.plugins.llm.openai import OpenAILLMProvider

            inner = OpenAILLMProvider.wrap(transport, row, call_kinds=("llm",))
            return cls(
                inner,
                cache_path=tempfile.mkdtemp(prefix="mas-kit-llm-") + "/c.json",
                allow_read=cache_on,
                allow_write=cache_on,
            )
        if transport is None:
            return cls.from_infra_spec(row)
        return cls.wrap(transport, row, call_kinds=("llm",))


def declared(s: LlmProviderSubject) -> set[str]:
    """The optional features the provider class declares: an ``http_timeout`` setting in its constructor."""
    import inspect

    from mas.runtime.registry import get_registry

    info = get_registry().resolve_by_type("llm_provider", s.name)
    assert info is not None, f"no llm_provider plugin named {s.name!r}"
    cls = info.load_class()
    found = {"timeout"} if "http_timeout" in inspect.signature(cls.__init__).parameters else set()
    found |= {name for name in ("listing", "probe") if callable(getattr(cls, name, None))}
    if callable(getattr(cls, "listing", None)):
        found.add("typed_sent")  # a provider that serves its endpoint over http says whether a failed request left
    return found


def _ok(subject: LlmProviderSubject, status: int = 200, body: dict | None = None) -> FakeTransport:
    wire = wire_of("openai" if subject.name == "cache" else subject.name)
    payload = body if body is not None else wire.text("hello from the model")
    return FakeTransport(lambda r: httpx.Response(status, json=payload, request=r))


def _chat(provider: Any, **kwargs: Any) -> dict:
    kwargs.setdefault("model", "kit-model")
    kwargs.setdefault("messages", [{"role": "user", "content": "q"}])
    return asyncio.run(asyncio.wait_for(provider.achat_completion(**kwargs), 20))


def _family(s: LlmProviderSubject) -> Wire:
    return wire_of("openai" if s.name == "cache" else s.name)


def _walk_keys(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [k for k in value if isinstance(k, str)] + [k for v in value.values() for k in _walk_keys(v)]
    if isinstance(value, list):
        return [k for v in value for k in _walk_keys(v)]
    return []


# --- the invariants --------------------------------------------------------------------------------------------


@invariant(
    "LP-01", "A text answer comes back as the assistant message the engine reads: its text as content, no tool calls."
)
def _text_answer(s: LlmProviderSubject) -> None:
    for text in ("hello from the model", "héllo 日本語 \U0001f600\nline two", "x" * 20_000, '{"json": true}'):
        t = FakeTransport(lambda r, text=text: httpx.Response(200, json=_family(s).text(text), request=r))
        out = _chat(s.provider(t))
        assert isinstance(out, dict), f"the answer is a {type(out).__name__}"
        assert out.get("content") == text, f"a text answer came back as content {str(out.get('content'))[:60]!r}"
        assert not out.get("tool_calls"), f"a text answer carries tool calls {out.get('tool_calls')}"
        usage = out.get("usage")
        if usage is not None:
            assert isinstance(usage, dict), "usage is not a mapping"


@invariant(
    "LP-02", "A tool-call answer comes back as tool calls: an id, a function name, and its arguments as JSON text."
)
def _tool_answer(s: LlmProviderSubject) -> None:
    for args in ({"q": "x"}, {"q": "é 日本", "n": [1, 2, {"k": None}]}, {}):
        t = FakeTransport(lambda r, a=args: httpx.Response(200, json=_family(s).tool("lookup", a), request=r))
        out = _chat(s.provider(t), tools=TOOLS)
        calls = out.get("tool_calls") or []
        assert len(calls) == 1, f"one tool call was asked, the message holds {len(calls)}"
        call = calls[0]
        assert isinstance(call.get("id"), str) and call["id"], f"the tool call has no id: {call}"
        fn = call.get("function") or {}
        assert fn.get("name") == "lookup", f"the tool call names {fn.get('name')!r}"
        assert isinstance(fn.get("arguments"), str), (
            f"arguments are a {type(fn.get('arguments')).__name__}, not JSON text"
        )
        assert json.loads(fn["arguments"]) == args, f"the arguments came back as {fn['arguments']!r}, not {args!r}"
        assert not out.get("content"), f"a tool-call answer also holds the text {out.get('content')!r}"


@invariant(
    "LP-03", "Every message reaches the wire: each text of the conversation, the system prompt and the tool results."
)
def _messages_reach_the_wire(s: LlmProviderSubject) -> None:
    t = _ok(s)
    messages = [
        {"role": "system", "content": "SYS-MARK-1"},
        {"role": "user", "content": "USER-MARK-2 héllo 日本"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": '{"q": "ARG-MARK-3"}'}}
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "RESULT-MARK-4"},
        {"role": "assistant", "content": "ASSISTANT-MARK-5"},
        {"role": "user", "content": "LAST-MARK-6"},
    ]
    _chat(s.provider(t), messages=messages, tools=TOOLS)
    wire = json.dumps(json.loads(t.wire_text().split("\n", 1)[1]), ensure_ascii=False)
    for mark in ("SYS-MARK-1", "USER-MARK-2", "ARG-MARK-3", "RESULT-MARK-4", "ASSISTANT-MARK-5", "LAST-MARK-6"):
        assert mark in wire, f"{mark} never reached the wire"
    assert "lookup" in wire, "the tool's name never reached the wire"
    assert wire.index("USER-MARK-2") < wire.index("RESULT-MARK-4") < wire.index("LAST-MARK-6"), (
        "the messages were reordered"
    )


@invariant("LP-04", "The model and the tools asked for are the ones on the wire, each tool once.")
def _model_and_tools(s: LlmProviderSubject) -> None:
    t = _ok(s)
    _chat(s.provider(t), model="kit-model-é-7", tools=TOOLS)
    text = t.wire_text()
    assert "kit-model-é-7" in text or "kit-model-%C3%A9-7" in text, "the model asked for is not on the wire"
    assert text.count('"lookup"') == 1, f"the tool is on the wire {text.count(chr(34) + 'lookup' + chr(34))} times"


@invariant("LP-05", "At most one output-token limit goes on the wire, whichever of the two the caller set, or both.")
def _one_limit(s: LlmProviderSubject) -> None:
    for limits in (
        {"max_tokens": 100},
        {"max_completion_tokens": 200},
        {"max_tokens": 100, "max_completion_tokens": 200},
        {},
    ):
        t = _ok(s)
        _chat(s.provider(t), **limits)
        found = [k for k in _walk_keys(t.body()) if k in LIMIT_KEYS]
        assert len(found) <= 1, f"limits {limits} put {found} on the wire"
    t = _ok(s)
    _chat(s.provider(t), max_tokens=123)
    assert "123" in json.dumps(t.body()), "the limit the caller set is not on the wire"


@invariant(
    "LP-06",
    "The key travels in a header and nowhere else: not in the body, the url, the answer or the provider's text.",
)
def _key_in_header_only(s: LlmProviderSubject) -> None:
    t = _ok(s)
    provider = s.provider(t)
    out = _chat(provider, messages=[{"role": "user", "content": "q"}], tools=TOOLS)
    request = t.requests[-1]
    assert any(KEY in v for v in request.headers.values()), "the key was sent in no header"
    assert KEY not in str(request.url) and KEY not in (request.content or b"").decode("utf-8", "replace"), (
        "the key is in the url or the body"
    )
    for shown in (repr(provider), str(provider), json.dumps(out, default=str)):
        assert KEY not in shown, "the key shows in the provider's text or its answer"


@invariant(
    "LP-07", "A key is not sent over plain http to a host that is not local: the call fails and nothing is sent."
)
def _plain_http(s: LlmProviderSubject) -> None:
    from mas.runtime.reliability.classes import ClassifiedFailure

    for base in ("http://llm.example.com/v1", "http://203.0.113.9/v1", "http://llm.example.com:80"):
        t = _ok(s)
        provider = s.provider(t, api_base=base)
        try:
            _chat(provider)
        except ClassifiedFailure:
            pass
        except Exception as exc:
            raise AssertionError(f"{base}: raised {type(exc).__name__}, not ClassifiedFailure") from exc
        else:
            raise AssertionError(f"{base}: the call went through over plain http with a key")
        assert not t.requests, f"{base}: {len(t.requests)} request(s) were sent"


def _failing(
    s: LlmProviderSubject, respond: Callable[[httpx.Request], httpx.Response]
) -> tuple[BaseException, FakeTransport]:
    t = FakeTransport(respond)
    try:
        _chat(s.provider(t))
    except BaseException as exc:  # noqa: BLE001
        return exc, t
    raise AssertionError("the call returned an answer")


@invariant(
    "LP-08",
    "A vendor that fails (status, timeout, bad body) raises ClassifiedFailure: never a hang, a bare error or a reply.",
)
def _typed_failures(s: LlmProviderSubject) -> None:
    from mas.runtime.reliability.classes import ClassifiedFailure

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    cases = {
        "401": lambda r: httpx.Response(401, json={"error": {"message": "bad key"}}, request=r),
        "429": lambda r: httpx.Response(
            429, json={"error": {"message": "slow down"}}, headers={"retry-after": "1"}, request=r
        ),
        "500": lambda r: httpx.Response(500, text="boom", request=r),
        "400": lambda r: httpx.Response(400, json={"error": {"message": "bad request"}}, request=r),
        "not json": lambda r: httpx.Response(200, text="<html>oops</html>", request=r),
        "empty": lambda r: httpx.Response(200, content=b"", request=r),
        "timeout": timeout,
        "refused": refused,
    }
    for label, respond in cases.items():
        exc, _t = _failing(s, respond)
        assert isinstance(exc, ClassifiedFailure), f"{label}: raised {type(exc).__name__}: {str(exc)[:80]}"
        assert not isinstance(exc, asyncio.TimeoutError), f"{label}: the call hung"


@invariant("LP-09", "A failure shows no secret and carries no response: the vendor's text, url and key stay out of it.")
def _failure_is_clean(s: LlmProviderSubject) -> None:
    def echoing(request: httpx.Request) -> httpx.Response:
        auth = " ".join(request.headers.values())
        return httpx.Response(401, json={"error": {"message": f"invalid key {KEY}; you sent {auth}"}}, request=request)

    exc, _t = _failing(s, echoing)
    shown = f"{exc}|{exc!r}|{getattr(exc, 'args', '')}"
    assert KEY not in shown, "a failure shows the key the vendor echoed"
    chain = [exc.__cause__, exc.__context__]
    assert not any(isinstance(c, httpx.HTTPStatusError) for c in chain), "a failure carries the vendor's response"


@invariant("LP-10", "It leaves the caller's messages, tools and options as they were, however it maps them.")
def _no_mutation(s: LlmProviderSubject) -> None:
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": [{"type": "text", "text": "multi"}]},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "r"},
        {"role": "user", "content": "q"},
    ]
    tools, extra = copy.deepcopy(TOOLS), {"k": "v"}
    before = copy.deepcopy((messages, tools, extra))
    _chat(s.provider(_ok(s)), messages=messages, tools=tools, extra_body=extra, max_tokens=50, temperature=0.2)
    assert (messages, tools, extra) == before, "a message, a tool or an option the caller passed was changed"


@invariant("LP-11", "It keeps nothing between calls: a provider that served others sends what a fresh one sends.")
def _no_hidden_state(s: LlmProviderSubject) -> None:
    def sent(provider: Any, t: FakeTransport) -> str:
        _chat(provider, messages=[{"role": "user", "content": "same"}], tools=TOOLS, max_tokens=64)
        return t.wire_text()

    t1 = _ok(s)
    used = s.provider(t1)
    for i in range(3):
        _chat(used, messages=[{"role": "user", "content": f"other {i}"}, {"role": "assistant", "content": "x"}])
    t2 = _ok(s)
    assert sent(used, t1) == sent(s.provider(t2), t2), "a used provider sent a request that a fresh one does not send"


def _sse_response(body: bytes, request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"}, request=request)


class _Cut(httpx.AsyncByteStream):
    """A body that gives its first bytes and then drops the connection."""

    def __init__(self, head: bytes) -> None:
        self.head = head

    async def __aiter__(self):  # noqa: ANN204
        yield self.head
        raise httpx.ReadError("connection reset by peer")


def _tool_answer_of(args: dict) -> tuple[str, dict]:
    return ("lookup", args)


TEXTS = ("hello from the model", "héllo 日本語 \U0001f600\nline two", '{"json": true}', "x" * 3000)


def _streamed(
    s: LlmProviderSubject, respond: Callable[[httpx.Request], httpx.Response], **kw: Any
) -> tuple[dict, list]:
    t = FakeTransport(respond)
    seen: list[str] = []
    out = _chat(s.provider(t), stream=True, on_stream_chunk=seen.append, **kw)
    assert len(t.requests) == 1, f"a streamed call sent {len(t.requests)} requests"
    return out, seen


@invariant(
    "LP-12",
    "A streamed answer is the answer in one piece: its text and tool calls come back whole, the chunks shown "
    "along the way add up to the text, and a stream that fails or is cut raises ClassifiedFailure.",
)
def _streaming(s: LlmProviderSubject) -> None:
    from mas.runtime.reliability.classes import ClassifiedFailure

    wire = _family(s)
    assert wire.stream is not None, f"the kit has no stream of the wire of {s.name!r}"
    for text in TEXTS:
        body = wire.stream([], _chunks(text), None)
        out, seen = _streamed(s, lambda r, b=body: _sse_response(b, r))
        assert out.get("content") == text, f"a streamed text came back as {str(out.get('content'))[:60]!r}"
        assert not out.get("tool_calls"), f"a streamed text carries tool calls {out.get('tool_calls')}"
        assert "".join(seen) == text, f"the chunks shown add up to {''.join(seen)[:60]!r}, not the text"
        whole, _ = _streamed_whole(s, text)
        assert out.get("finish_reason") == whole.get("finish_reason"), "a stream ends with another finish reason"
    for args in ({"q": "x"}, {"q": "é 日本", "n": [1, 2, {"k": None}]}, {}):
        body = wire.stream([], [], _tool_answer_of(args))
        out, _seen = _streamed(s, lambda r, b=body: _sse_response(b, r), tools=TOOLS)
        calls = out.get("tool_calls") or []
        assert len(calls) == 1, f"a streamed tool call came back as {len(calls)} calls"
        fn = calls[0].get("function") or {}
        assert calls[0].get("id") and fn.get("name") == "lookup", f"a streamed call lost its id or name: {calls[0]}"
        assert isinstance(fn.get("arguments"), str) and json.loads(fn["arguments"]) == args, (
            f"the streamed arguments are {fn.get('arguments')!r}, not {args!r}"
        )
        assert not out.get("content"), f"a streamed tool call also holds the text {out.get('content')!r}"
    t = FakeTransport(lambda r: _sse_response(wire.stream([], _chunks("key check"), None), r))
    _chat(s.provider(t), stream=True)
    request = t.requests[-1]
    assert any(KEY in v for v in request.headers.values()), "a streamed call sent the key in no header"
    assert KEY not in str(request.url) and KEY not in (request.content or b"").decode("utf-8", "replace"), (
        "a streamed call put the key in the url or the body"
    )
    if wire.stream_error is None:
        return
    partial = _chunks("a partial answer")[:2]
    for label, respond in (
        ("an error event", lambda r: _sse_response(wire.stream_error(partial, "overloaded"), r)),
        (
            "a dropped connection",
            lambda r: httpx.Response(
                200,
                stream=_Cut(wire.stream([], partial, None)),
                headers={"content-type": "text/event-stream"},
                request=r,
            ),
        ),
    ):
        t = FakeTransport(respond)
        try:
            out = _chat(s.provider(t), stream=True, on_stream_chunk=lambda _c: None)
        except ClassifiedFailure as exc:
            assert KEY not in f"{exc}|{exc!r}", f"the failure of {label} shows the key"
        except Exception as exc:
            raise AssertionError(f"{label} raised {type(exc).__name__}, not ClassifiedFailure") from exc
        else:
            raise AssertionError(f"{label} after a partial answer came back as an answer: {str(out)[:80]}")


def _streamed_whole(s: LlmProviderSubject, text: str) -> tuple[dict, FakeTransport]:
    t = FakeTransport(lambda r: httpx.Response(200, json=_family(s).text(text), request=r))
    return _chat(s.provider(t)), t


@invariant(
    "LP-13",
    "Reasoning stays out of the answer: with reasoning in the vendor's reply, whole or streamed, the content is "
    "the answer alone, and the reasoning is not handed on unless the caller asked for it.",
)
def _reasoning(s: LlmProviderSubject) -> None:
    wire = _family(s)
    assert wire.think is not None, f"the kit has no reasoning of the wire of {s.name!r}"
    thought, answer = "THOUGHT-7f2 first I weigh the options", "the final ANSWER-9c1"
    shapes = [("whole", lambda r: httpx.Response(200, json=wire.think(thought, answer), request=r), {})]
    if wire.stream is not None:
        body = wire.stream(_chunks(thought), _chunks(answer), None)
        shapes.append(("streamed", lambda r, b=body: _sse_response(b, r), {"stream": True}))
    for label, respond, kw in shapes:
        out = _chat(s.provider(FakeTransport(respond)), **kw)
        assert out.get("content") == answer, f"{label}: the content is {str(out.get('content'))[:80]!r}, not the answer"
        assert "THOUGHT-7f2" not in json.dumps(out, default=str), f"{label}: the reasoning was handed on by default"
        kept = _chat(s.provider(FakeTransport(respond)), reasoning={"exclude": False}, **kw)
        assert kept.get("content") == answer, (
            f"{label}: asking for the reasoning put it in the content: {str(kept.get('content'))[:80]!r}"
        )
        for call in kept.get("tool_calls") or []:
            assert "THOUGHT-7f2" not in json.dumps(call), f"{label}: the reasoning went into a tool call"


def _cached(s: LlmProviderSubject, t: FakeTransport, path: Any) -> Any:
    """The provider behind the engine's read-through cache, on a file of its own."""
    if s.name == "cache":
        return s.provider(t, cache_on=True)
    from mas.library.standard.lib.llm.providers import wrap_llm_provider_cache

    return wrap_llm_provider_cache(s.provider(t), cache_path=path)


@invariant(
    "LP-14",
    "Behind the read-through cache the answer is cached whole: the same question asked again sends nothing and "
    "gets the same text and tool calls, and a change of message, model, tools, temperature or limit is a miss.",
)
def _cache(s: LlmProviderSubject) -> None:
    from pathlib import Path

    wire = _family(s)
    for label, payload, extra in (
        ("text", wire.text("cached answer é 日本\nline two"), {}),
        ("tool call", wire.tool("lookup", {"q": "é", "n": [1, 2]}), {"tools": TOOLS}),
    ):
        t = FakeTransport(lambda r, p=payload: httpx.Response(200, json=p, request=r))
        provider = _cached(s, t, Path(tempfile.mkdtemp(prefix="mas-kit-cache-")) / "c.json")
        messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "the question"}]
        first = _chat(provider, messages=copy.deepcopy(messages), temperature=0.2, max_tokens=50, **extra)
        sent = len(t.requests)
        assert sent == 1, f"{label}: the first call sent {sent} requests"
        again = _chat(provider, messages=copy.deepcopy(messages), temperature=0.2, max_tokens=50, **extra)
        assert len(t.requests) == sent, f"{label}: the same question was sent to the vendor again"
        assert again.get("content") == first.get("content"), f"{label}: a cached text differs from the first answer"
        lost = {k: v for k, v in first.items() if k != "_mas_cache_status" and again.get(k) != v}
        assert not lost, f"{label}: a cached answer lost or changed {sorted(lost)} of the first answer"
        assert [c.get("function") for c in again.get("tool_calls") or []] == [
            c.get("function") for c in first.get("tool_calls") or []
        ], f"{label}: the cached tool calls differ from the first answer"
        variants = {
            "message": {"messages": [*messages[:1], {"role": "user", "content": "another question"}]},
            "model": {"model": "kit-model-2"},
            "temperature": {"temperature": 0.9},
            "limit": {"max_tokens": 51},
        }
        if extra:
            variants["tools"] = {"tools": [{**TOOLS[0], "function": {**TOOLS[0]["function"], "description": "other"}}]}
        for what, change in variants.items():
            before = len(t.requests)
            kw = {"messages": copy.deepcopy(messages), "temperature": 0.2, "max_tokens": 50, **extra, **change}
            _chat(provider, **kw)
            assert len(t.requests) == before + 1, f"{label}: a change of {what} was answered from the cache"


class _Silent:
    """A server that takes connections and never answers: what a stuck vendor looks like."""

    def __init__(self) -> None:
        import socket
        import threading

        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.held: list[Any] = []
        self.alive = True
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while self.alive:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.held.append(conn)

    def stop(self) -> None:
        self.alive = False
        self.sock.close()
        for conn in self.held:
            conn.close()


@invariant(
    "LP-15",
    "The timeout it is configured with is the time it waits: a vendor that never answers fails with "
    "ClassifiedFailure after about that time, whatever the value, never at once and never a hang.",
)
def _timeout_value(s: LlmProviderSubject) -> None:
    import time

    from mas.runtime.reliability.classes import ClassifiedFailure

    server = _Silent()
    try:
        waited: dict[float, float] = {}
        warmed = False
        # an unmeasured first call pays the one-time set-up, so a busy runner cannot skew the two timings
        for timeout in (0.3, 0.3, 0.9):
            provider = s.provider(None, api_base=f"http://127.0.0.1:{server.port}/v1", timeout=timeout)
            started = time.monotonic()
            try:
                asyncio.run(
                    asyncio.wait_for(
                        provider.achat_completion(model="m", messages=[{"role": "user", "content": "q"}]), 20
                    )
                )
            except ClassifiedFailure:
                pass
            except TimeoutError as exc:
                raise AssertionError(f"timeout={timeout}: the call was still waiting after 20s") from exc
            except Exception as exc:
                raise AssertionError(f"timeout={timeout}: raised {type(exc).__name__}, not ClassifiedFailure") from exc
            else:
                raise AssertionError(f"timeout={timeout}: a vendor that never answers gave an answer")
            if timeout == 0.3 and not warmed:
                warmed = True
                continue
            waited[timeout] = time.monotonic() - started
            # the upper bound is wide: a busy runner makes the first call of a worker slow to set up
            assert timeout * 0.7 <= waited[timeout] <= timeout + 8.0, (
                f"timeout={timeout}: the call gave up after {waited[timeout]:.2f}s"
            )
        assert waited[0.9] > waited[0.3] + 0.2, "a longer timeout did not make the call wait longer"
    finally:
        server.stop()


_MODELS = {"data": [{"id": "kit-a"}, {"id": "kit-b"}], "models": [{"name": "models/kit-a"}, {"name": "models/kit-b"}]}


def _refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


def _no_answer(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("no answer", request=request)


@invariant(
    "LP-16",
    "listing() asks the endpoint for its models each time, with the key in a header only, and answers their names; a "
    "protocol that cannot list says ScanUnsupported and sends nothing; a failure is a ClassifiedFailure.",
)
def _listing(s: LlmProviderSubject) -> None:
    from mas.runtime.contracts.provider_directory import ScanUnsupported
    from mas.runtime.reliability.classes import ClassifiedFailure

    t = FakeTransport(lambda r: httpx.Response(200, json=_MODELS, request=r))
    provider = s.provider(t)
    try:
        names = asyncio.run(asyncio.wait_for(provider.listing(), 20))
    except ScanUnsupported:
        assert not t.requests, "a provider that cannot list sent a request"
        return
    assert sorted(names) == ["kit-a", "kit-b"], f"it listed {list(names)!r}, the endpoint serves kit-a and kit-b"
    asyncio.run(asyncio.wait_for(provider.listing(), 20))
    assert len(t.requests) == 2, f"two listings sent {len(t.requests)} request(s): it must ask each time"
    for request in t.requests:
        assert request.method == "GET", f"it listed with {request.method}"
        assert KEY not in str(request.url) and KEY.encode() not in (request.content or b""), (
            "the key is in the url or the body of the listing request"
        )
        assert b"messages" not in (request.content or b""), "the listing request carries a prompt"
    for label, respond in (
        ("500", lambda r: httpx.Response(500, text="boom", request=r)),
        ("timeout", _no_answer),
        ("refused", _refuse),
        ("not a list", lambda r: httpx.Response(200, json={"unexpected": True}, request=r)),
    ):
        try:
            asyncio.run(asyncio.wait_for(s.provider(FakeTransport(respond)).listing(), 20))
        except ClassifiedFailure:
            continue
        except Exception as exc:
            raise AssertionError(f"{label}: raised {type(exc).__name__}, not ClassifiedFailure") from exc
        raise AssertionError(f"{label}: a listing that failed returned names")


@invariant(
    "LP-17",
    "probe() is one cheap request that carries no prompt and no key outside a header: ok when the endpoint answers, "
    "not ok when it is down or answers 5xx, and it never raises.",
)
def _probe(s: LlmProviderSubject) -> None:
    from mas.runtime.reliability.provider_caps import Probe

    t = FakeTransport(lambda r: httpx.Response(200, json=_MODELS, request=r))
    got = asyncio.run(asyncio.wait_for(s.provider(t).probe(), 20))
    assert isinstance(got, Probe) and got.ok is True, f"a live endpoint probed as {got!r}"
    assert len(t.requests) == 1, f"a probe sent {len(t.requests)} requests"
    request = t.requests[0]
    assert request.method == "GET" and not request.content, "a probe is a bare GET"
    assert KEY not in str(request.url), "the key is in the url of the probe"
    for label, respond in (
        ("refused", _refuse),
        ("timeout", _no_answer),
        ("502", lambda r: httpx.Response(502, text="bad gateway", request=r)),
    ):
        try:
            got = asyncio.run(asyncio.wait_for(s.provider(FakeTransport(respond)).probe(), 20))
        except Exception as exc:
            raise AssertionError(f"{label}: probe() raised {type(exc).__name__}") from exc
        assert got.ok is False and got.error, f"{label}: a down endpoint probed as {got!r}"


@invariant(
    "LP-18",
    "A failed call says whether its request left: a refused connection, a failed lookup and a key refused on plain "
    "http are sent=False, a timeout waiting for the answer and a 5xx are sent=True.",
)
def _sent(s: LlmProviderSubject) -> None:
    from mas.runtime.reliability.classes import ClassifiedFailure

    def connect_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow connect", request=request)

    def unresolved(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[Errno 8] nodename nor servname provided", request=request)

    for label, respond, sent in (
        ("refused", _refuse, False),
        ("connect timeout", connect_timeout, False),
        ("no such host", unresolved, False),
        ("read timeout", _no_answer, True),
        ("500", lambda r: httpx.Response(500, text="boom", request=r), True),
        ("400", lambda r: httpx.Response(400, json={"error": {"message": "bad"}}, request=r), True),
    ):
        exc, _t = _failing(s, respond)
        assert isinstance(exc, ClassifiedFailure), f"{label}: raised {type(exc).__name__}"
        assert exc.sent is sent, f"{label}: sent is {exc.sent}, the request {'left' if sent else 'never left'}"
    t = _ok(s)
    try:
        _chat(s.provider(t, api_base="http://llm.example.com/v1"))
    except ClassifiedFailure as exc:
        assert exc.sent is False, "a key refused on plain http says the request left"
    else:
        raise AssertionError("a key went over plain http")
    assert not t.requests


KIT = Kit(INVARIANTS, "llm_provider", declared)
run_invariants = KIT.run


class LlmProviderConformance(Conformance):
    """Pytest mixin: subclass it, set ``plugin_name`` (a registered ``llm_provider``), and every invariant runs."""

    kit = KIT

    plugin_name: str = "openai"
    build: Callable[[FakeTransport, dict], Any] | None = None

    def _subject(self) -> LlmProviderSubject:
        return LlmProviderSubject(lambda: None, self.plugin_name, type(self).__dict__.get("build") or self.build)
