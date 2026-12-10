#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A conversation is the contextId behind its caller (``conversation_id``), never the caller-chosen id alone."""

from __future__ import annotations

from fastapi.testclient import TestClient
from library_ioa.plugins.a2a.exposure import A2AExposure
from mas.ctl.session.exposure import make_runtime_handler
from mas.library.standard.lib.stack import caller_owner, conversation_id
from test_exposure import _stop_instance

ALICE = "a" * 40
BOB = "b" * 40


def test_over_http_two_admitted_callers_on_one_context_id_stay_apart() -> None:
    # kills: the listener passing no caller to the handler, so the derivation never applies on the wire
    from secret_fakes import bound_secrets

    handler = make_runtime_handler(_stop_instance())
    endpoint = {
        "protocol": "a2a",
        "usage": "listen",
        "url": "http://127.0.0.1:8124",
        "a2a": {"admission": {"callers": {"alice": {"secret": "alice"}, "bob": {"secret": "bob"}}}},
    }
    with bound_secrets({"alice": ALICE, "bob": BOB}):
        app = A2AExposure(endpoint=endpoint).build_app(
            {"metadata": {"name": "solo"}, "spec": {"description": "l"}}, handler
        )

        def send(client: TestClient, token: str, text: str) -> dict:
            response = client.post(
                "/",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "SendMessage",
                    "params": {
                        "message": {
                            "role": "ROLE_USER",
                            "parts": [{"text": text}],
                            "messageId": f"m-{text}",
                            "contextId": "shared",
                        }
                    },
                },
                headers={"A2A-Version": "1.0", "Authorization": f"Bearer {token}"},
            )
            assert response.status_code == 200, response.text
            return response.json()

        with TestClient(app) as client:
            send(client, ALICE, "from alice")
            send(client, BOB, "from bob")
    alice = handler.manager.get(conversation_id(caller_owner("alice"), "shared"))
    bob = handler.manager.get(conversation_id(caller_owner("bob"), "shared"))
    assert [u for u, _ in alice.instance.driver.ctx.turn_history] == ["from alice"]
    assert [u for u, _ in bob.instance.driver.ctx.turn_history] == ["from bob"]
