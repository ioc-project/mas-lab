#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One A2A endpoint, two kinds of message: plain text starts the agent, a registered media type goes to its handler."""

from __future__ import annotations

from fastapi.testclient import TestClient
from library_ioa.plugins.a2a.exposure import A2AExposure

CONCORD = "application/vnd.ioc-project.concord+xml"
MANIFEST = {"metadata": {"name": "solo"}, "spec": {"description": "listener"}}
ENDPOINT = {"protocol": "a2a", "usage": "listen", "url": "http://127.0.0.1:8124"}


def _app(turns: list, got: list):
    def handler(prompt, **kwargs):
        turns.append(prompt)
        return {"text": "llm", "context_id": kwargs.get("session_id")}

    def protocol(texts, session_id, caller):
        got.append((texts, session_id))
        return "<ack/>"

    return A2AExposure(endpoint=ENDPOINT, protocols={CONCORD: protocol}).build_app(MANIFEST, handler)


def _send(client: TestClient, parts: list[dict]) -> dict:
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "SendMessage",
        "params": {"message": {"role": "ROLE_USER", "parts": parts, "messageId": "m1", "contextId": "c1"}},
    }
    return client.post("/", json=body, headers={"A2A-Version": "1.0"}).json()


def _reply_parts(answer: dict) -> list[dict]:
    result = answer["result"]
    message = result.get("message") or result["task"]["status"]["message"]
    return message["parts"]


def test_the_card_lists_the_protocol_media_type_next_to_plain_text() -> None:
    # kills: a card that refuses the part before the handler sees it
    with TestClient(_app([], [])) as client:
        card = client.get("/.well-known/agent-card.json").json()
    assert card["defaultInputModes"] == ["text/plain", CONCORD]
    assert card["defaultOutputModes"] == ["text/plain", CONCORD]


def test_a_protocol_message_goes_to_its_handler_and_the_agent_is_not_called() -> None:
    # kills: protocol text reaching the model; a reply without the media type
    turns: list = []
    got: list = []
    with TestClient(_app(turns, got)) as client:
        answer = _send(client, [{"text": "<concord/>", "mediaType": CONCORD}])
    assert turns == []
    assert got and got[0][0] == ["<concord/>"]
    parts = _reply_parts(answer)
    assert parts[0]["text"] == "<ack/>"
    assert parts[0]["mediaType"] == CONCORD


def test_a_plain_message_still_starts_the_agent() -> None:
    # kills: the registry taking over every message
    turns: list = []
    got: list = []
    with TestClient(_app(turns, got)) as client:
        answer = _send(client, [{"text": "hello"}])
    assert turns == ["hello"]
    assert got == []
    assert _reply_parts(answer)[0]["text"] == "llm"


def test_a_message_that_mixes_plain_and_protocol_parts_is_not_run() -> None:
    # kills: a message that is half model input, half protocol
    turns: list = []
    got: list = []
    with TestClient(_app(turns, got)) as client:
        _send(client, [{"text": "hi"}, {"text": "<concord/>", "mediaType": CONCORD}])
    assert turns == [] and got == []


def test_a_media_type_the_card_does_not_list_is_refused() -> None:
    # kills: accepting any media type
    turns: list = []
    with TestClient(_app(turns, [])) as client:
        answer = _send(client, [{"text": "x", "mediaType": "application/x-other"}])
    assert "error" in answer
    assert turns == []
